"""Secondary source-confirmed static import diagnostics; no hidden runtime oracle."""

import ast
import hashlib
import json
import re
from pathlib import Path

import duckdb

import query
from fetch import digest
from frames import SHA


def cases():
    assert (
        digest(Path("fresh.json"))
        == "f49f9c9c998605305daf19f7cd75574f27022d2ae01057d69b6a0702b68139fd"
    )
    assert digest(Path("test.parquet")) == SHA
    for row in json.load(open("fresh.json")):
        i = row["id"]
        assert i not in query.exclude and row["commit"] not in query.hashes
        root = Path("roots", i).resolve()
        issue = (
            duckdb.execute(
                "select problem_statement from read_parquet('test.parquet') where instance_id=? and base_commit=? and repo=?",
                [i, row["commit"], row["repo"]],
            )
            .fetchone()[0]
            .splitlines()
        )
        k = row["k"]
        code = issue[k + 1].strip()
        assert hashlib.sha256(code.encode()).hexdigest() == row["input_sha"]
        m = re.fullmatch(
            r"""\s*(?:File ["'](.+?\.py)["'], line ([0-9]+), in (\w+)|([\w./-]+\.py):([0-9]+): in (\w+))\s*""",
            issue[k],
        )
        source, line, fn = m.groups()[:3] if m[1] else m.groups()[3:]
        path = query.pathify(row["repo"], source)
        assert digest(root / path) == row["caller_sha"]
        assert (root / path).read_text().splitlines()[int(line) - 1].strip() == code
        candidates = [str(row["module"]) + ext for ext in (".py", "/__init__.py")]
        matches = []
        for file in candidates:
            if not (root / file).is_file():
                continue
            for n in ast.parse((root / file).read_text()).body:
                if (
                    isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                    and n.name == row["symbol"]
                ):
                    matches.append(
                        (file, min([n.lineno] + [d.lineno for d in n.decorator_list]), n.end_lineno)
                    )
        gold = matches[0] if len(matches) == 1 else None
        yield dict(
            id=i,
            repo=row["repo"],
            kind="fresh",
            root=root,
            path=path,
            line=int(line),
            error_text=f'File "{path}", line {line}, in {fn}\n    {code}',
            args={},
            gold=gold,
            caller="exact",
            callee="static" if gold else "missing",
            method=False,
        )
