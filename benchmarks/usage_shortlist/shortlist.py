"""Opt-in evaluation adapter for reviewed public Python source, not a Vektor runtime tool."""
from __future__ import annotations

import argparse
import ast
from collections import defaultdict
from contextlib import ExitStack
from dataclasses import dataclass
import hashlib
import json
import keyword
import os
from pathlib import Path
import re
import stat
import subprocess
import sys


MAX_OWNERS = 3
MAX_FILES = 1024
MAX_FILE_BYTES = 512 * 1024
MAX_SCAN_BYTES = 32 * 1024 * 1024
SKIP_DIRS = {"__pycache__", "build", "coverage", "dist", "node_modules", "out", "target", "venv"}
OWNERS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def wire(obj):
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


def byte_upper_bound(text):
    """Conservative ceiling for byte-based BPEs; not an observed model token count."""
    return len(text.encode("utf-8"))


# Extra conservative fixture filters. These are not the native SecretDetector.
PRIVATE_MARKER = re.compile(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY[A-Z0-9 ]*-----|"
    rb"(?:gh[pousr]_|github_pat_|sk-(?:proj-)?|xox[baprs]-)[A-Za-z0-9_-]{10,}|"
    rb"(?:AKIA|ASIA|AROA|AIDA|AIPA|ANPA|ANVA|APKA)[A-Z0-9]{16}|"
    rb"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+|"
    rb"AIza[A-Za-z0-9_-]{35}|(?:sk|pk|rk)_(?:live|test)_[A-Za-z0-9]{16,}|"
    rb"(?i:(?:token|secret|key|password|passwd|pwd|credential|auth)"
    rb"\s*[:=]\s*[\x22\x27]?[A-Za-z0-9+/=_~!@#$%^&*.-]{16,})")


def admissible(path):
    parts = path.split("/")
    return (path.endswith(".py") and len(path.encode()) <= 1024
            and all(p and not p.startswith(".") and p not in SKIP_DIRS for p in parts)
            and not PRIVATE_MARKER.search(path.encode())
            and all(c.isprintable() and c not in "\\:" for c in path))


def _git(root, *args):
    # Git pathspec metacharacters in a tracked filename must never broaden the scope.
    return subprocess.run(["git", "--literal-pathspecs", "-C", str(root), *args],
                          check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          timeout=15).stdout


def eligible(root, paths):
    # ls-files -i -c applies current ignores even to tracked paths.
    if Path(os.fsdecode(_git(root, "rev-parse", "--show-toplevel").rstrip(b"\n"))) != root:
        raise ValueError("root must be the Git worktree root")
    allowed = set()
    for i in range(0, len(paths), 64):
        batch = paths[i:i+64]
        tracked = _git(root, "ls-files", "-cz", "--", *batch).split(b"\0")
        # This flag *replaces* Git's per-directory .gitignore name; combining
        # it with --exclude-standard silently conceals newly ignored tracked files.
        git_ignored = _git(root, "ls-files", "-ciz", "--exclude-standard",
                           "--", *batch).split(b"\0")
        extra_ignored = _git(root, "ls-files", "-ciz", "--exclude-per-directory=.ignore",
                             "--", *batch).split(b"\0")
        allowed.update(set(tracked) - set(git_ignored) - set(extra_ignored))
    return {p for p in paths if os.fsencode(p) in allowed}


def snapshot(root, rel):
    """Open below root without following symlinks; read a bounded regular file only."""
    parts = rel.split("/")
    with ExitStack() as stack:
        def opened(path, flags, parent=None):
            fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            stack.callback(os.close, fd)
            return fd
        directory = opened(root, os.O_RDONLY | os.O_DIRECTORY)
        for part in parts[:-1]:
            directory = opened(part, os.O_RDONLY | os.O_DIRECTORY, directory)
        fd = opened(parts[-1], os.O_RDONLY, directory)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES:
            raise ValueError("not a bounded regular file")
        with os.fdopen(fd, "rb", closefd=False) as source:
            data = source.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES or b"\0" in data or PRIVATE_MARKER.search(data):
        raise ValueError("unsupported source")
    return data


def lines_of(text):
    # Only Python's physical line delimiters, not form feed / Unicode separators.
    return re.findall(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+$", text)


@dataclass(frozen=True)
class Owner:
    name: str
    start: int
    end: int
    depth: int


def owners(tree, nlines):
    out = [Owner("<module>", 1, nlines, 0)]
    def walk(node, prefix, depth):
        if isinstance(node, OWNERS):
            prefix = (*prefix, node.name)
            depth += 1
            first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            out.append(Owner(".".join(prefix), first, node.end_lineno, depth))
        for child in ast.iter_child_nodes(node):
            walk(child, prefix, depth)
    walk(tree, (), 0)
    return out


def hit_lines(text, identifier):
    """Exact spelling (including strings/comments), not resolved references or dispatch."""
    for lineno, line in enumerate(lines_of(text), 1):
        for match in re.finditer(re.escape(identifier), line):
            a, b = match.span()
            # Python XID_Continue includes combining marks not matched by regex \w.
            if ((not a or not ("a"+line[a-1]).isidentifier())
                    and (b == len(line) or not ("a"+line[b]).isidentifier())):
                yield lineno
                break


@dataclass(frozen=True)
class Choice:
    path: str
    owner: Owner
    anchors: tuple
    count: int
    digest: bytes


def candidates(path, data, identifier):
    text = data.decode("utf-8")
    hits = list(hit_lines(text, identifier))
    if not hits:
        return []
    physical = lines_of(text)
    spans = owners(ast.parse(text), len(physical))
    # Sweep source order. Python named declarations are nested or disjoint.
    # For decorated nested definitions, their decorators belong to that declaration.
    ordered = iter(sorted(spans[1:], key=lambda o: (o.start, o.depth)))
    ahead = next(ordered, None)
    stack = [spans[0]]
    grouped = defaultdict(list)
    for ln in hits:
        while ahead and ahead.start <= ln:
            while len(stack) > 1 and stack[-1].end < ahead.start:
                stack.pop()
            stack.append(ahead)
            ahead = next(ordered, None)
        while len(stack) > 1 and stack[-1].end < ln:
            stack.pop()
        grouped[stack[-1]].append(ln)
    digest = hashlib.sha256(data).digest()
    return [Choice(path, owner, tuple(dict.fromkeys((ls[0], ls[-1]))), len(ls), digest)
            for owner, ls in grouped.items()]


class Session:
    """A frozen, path-scoped menu, followed by at most one current-file expansion."""
    def __init__(self, root, identifier, paths, *, meter=byte_upper_bound, budget=2000,
                 menu_budget=400):
        if not identifier.isidentifier() or keyword.iskeyword(identifier) or len(identifier)>128:
            raise ValueError("expected one literal Python identifier")
        if not 64 <= menu_budget <= budget - 65 or budget > 2000:
            raise ValueError("retain room for a read response within the 2k budget")
        self.root, self.meter, self.budget = Path(root).resolve(strict=True), meter, budget
        self.request = wire({"identifier":identifier})
        self.used, self.choices = False, []
        # Reserve both the next request and the largest normal failure response.
        menu_budget = min(menu_budget, budget - self.cost(self.request,
            self.read_request(3,2,64), wire({"status":"line_does_not_fit"})))
        roster = set()
        for i, path in enumerate(paths):
            if i >= MAX_FILES:
                raise ValueError("manifest too large; narrow the evaluator scope")
            if admissible(path):
                roster.add(path)
        paths = sorted(roster)
        self.scanned_bytes = 0
        skipped, pool = 0, []
        for path in sorted(eligible(self.root, paths)):
            try:
                data = snapshot(self.root, path)
                self.scanned_bytes += len(data)
                if self.scanned_bytes > MAX_SCAN_BYTES:
                    raise OverflowError("manifest exceeds scan budget")
                pool.extend(candidates(path, data, identifier))
            except (OSError, SyntaxError, UnicodeError, ValueError, RecursionError):
                skipped += 1
        items = []
        def render():
            return wire({"items":items,"omitted":len(pool)-len(items),"skipped":skipped})
        self.menu = render()
        if meter(self.menu+"\n") > menu_budget:
            raise ValueError("menu metadata does not fit")
        for c in pool[:MAX_OWNERS]:
            items.append({"k":len(items)+1,"p":c.path,"o":c.owner.name,
                          "l":c.anchors,"n":c.count})
            rendered = render()
            if meter(rendered+"\n") > menu_budget:
                items.pop()
                continue
            self.menu = rendered
            self.choices.append(c)

    def cost(self, *segments):
        """Every normalized visible protocol segment, including its line terminator."""
        return sum(self.meter(s+"\n") for s in segments)

    @staticmethod
    def read_request(choice, anchor=1, radius=16):
        return wire({"choice":choice,"anchor":anchor,"radius":radius})

    def read(self, choice, anchor=1, radius=16, *, _received=None):
        if self.used:
            raise ValueError("one read per session")
        self.used = True
        if any(type(x) is not int for x in (choice,anchor,radius)):
            raise ValueError("selection fields must be integers")
        request_cost = self.cost(self.read_request(choice, anchor, radius))
        if _received is not None:
            request_cost = max(request_cost, self.meter(_received))
        available = self.budget-self.cost(self.request, self.menu)-request_cost
        def status(name):
            resp = wire({"status":name})
            if self.cost(resp) > available:
                raise ValueError("status exceeds session budget")
            return resp
        if not 1<=choice<=len(self.choices) or not 0<=radius<=64:
            return status("invalid_selection")
        c = self.choices[choice-1]
        if not 1<=anchor<=len(c.anchors):
            return status("invalid_selection")
        try:
            if c.path not in eligible(self.root,[c.path]):
                return status("ineligible")
            data = snapshot(self.root,c.path)
        except (OSError, ValueError, subprocess.SubprocessError):
            return status("ineligible")
        if hashlib.sha256(data).digest() != c.digest:
            return status("stale")
        ls, pivot = lines_of(data.decode("utf-8")), c.anchors[anchor-1]
        for r in range(radius,-1,-1):
            lo,hi=max(c.owner.start,pivot-r),min(c.owner.end,pivot+r)
            out = wire({"status":"ok","path":c.path,"start":lo,"end":hi,
                        "source":"".join(ls[lo-1:hi])})
            if self.meter(out+"\n") <= available:
                return out
        return status("line_does_not_fit")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root",required=True)
    p.add_argument("--identifier",required=True)
    p.add_argument("--paths",type=Path,required=True,help="reviewed local public-source manifest")
    p.add_argument("--budget",type=int,default=2000)
    p.add_argument("--menu-budget",type=int,default=400)
    selection=p.add_mutually_exclusive_group()
    selection.add_argument("--choice",type=int,help="preselected noninteractive replay; not a previous session ID")
    selection.add_argument("--interactive",action="store_true",help="keep this menu alive for one JSON selection on stdin")
    p.add_argument("--anchor",type=int,default=1)
    p.add_argument("--radius",type=int,default=16)
    args=p.parse_args()
    # Bound both the manifest and each path instead of loading an arbitrary file.
    with args.paths.open("rb") as f:
        raw=f.read(MAX_FILES*1025+1)
    if len(raw)>MAX_FILES*1025:
        p.error("manifest too large")
    session=Session(args.root,args.identifier,raw.decode("utf-8").splitlines(),
                    budget=args.budget,menu_budget=args.menu_budget)
    print(session.menu, flush=True)
    if args.interactive:
        line=sys.stdin.buffer.readline(513)
        if not line or len(line)>512:
            p.error("one bounded JSON selection is required")
        try:
            sel=json.loads(line)
            if not isinstance(sel,dict) or not {"choice"}<=sel.keys()<= {"choice","anchor","radius"}:
                raise ValueError("invalid selection schema")
            print(session.read(**sel,_received=line.decode("utf-8")))
        except (ValueError,TypeError) as error:
            p.error(str(error))
    elif args.choice is not None:
        print(session.read(args.choice,args.anchor,args.radius))


if __name__ == "__main__":
    main()
