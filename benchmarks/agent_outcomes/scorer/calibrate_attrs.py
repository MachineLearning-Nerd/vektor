"""Independent calibration tests for the ordinary attrs 25.3.0 pre-init forwarding bug.
Run in a separate sandbox after the agent has stopped. This is not a runner sandbox.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

CASES = {
    "f2p": ["explicit_default", "explicit_factory", "mixed_params"],
    "p2p": ["keyword_only", "required", "omitted_default", "factory_fresh", "noarg_hook", "no_hook"]
}


def run_case(task_root, name):
    src = task_root.resolve(strict=True) / "src"
    sys.path.insert(0, str(src))
    import attrs
    import attr
    if not all(Path(x.__file__).resolve().is_relative_to(src) for x in (attrs, attr)):
        raise RuntimeError("tested installed attrs rather than checkout")
    seen = []
    if name == "explicit_default":
        @attrs.define
        class A:
            x: int = 9
            def __attrs_pre_init__(self, x): seen.append(x)
        result = A(31)
        return result.x == 31 and seen == [31]
    if name == "explicit_factory":
        @attrs.define
        class A:
            x: list = attrs.field(factory=list)
            def __attrs_pre_init__(self, x): seen.append(x)
        value = ["present"]
        return A(x=value).x is value and len(seen) == 1 and seen[0] is value
    if name == "mixed_params":
        @attrs.define
        class A:
            a: int
            b: int = 9
            c: int = attrs.field(kw_only=True)
            def __attrs_pre_init__(self, a, b, *, c): seen.append((a,b,c))
        A(1,2,c=3)
        return seen == [(1,2,3)]
    if name == "keyword_only":
        @attrs.define
        class A:
            x: int = attrs.field(default=9,kw_only=True)
            def __attrs_pre_init__(self, *, x): seen.append(x)
        A(x=8)
        return seen == [8]
    if name == "required":
        @attrs.define
        class A:
            x: int
            def __attrs_pre_init__(self, x): seen.append(x)
        A(42)
        return seen == [42]
    if name == "omitted_default":
        @attrs.define
        class A:
            x: int = 9
            def __attrs_pre_init__(self, x): seen.append(x)
        return A().x == 9 and seen == [9]
    if name == "factory_fresh":
        @attrs.define
        class A:
            x: list = attrs.field(factory=list)
        return A().x is not A().x
    if name == "noarg_hook":
        @attrs.define
        class A:
            x: int
            def __attrs_pre_init__(self): seen.append(True)
        A(7)
        return seen == [True]
    if name == "no_hook":
        @attrs.define
        class A:
            x: int = 9
        return A(3).x == 3 and A().x == 9
    raise ValueError(name)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("--single", choices=sum(CASES.values(), []))
    args = p.parse_args()
    if args.single:
        return 0 if run_case(args.root, args.single) else 1
    grades = {}
    for suite, names in CASES.items():
        grades[suite] = {}
        for name in names:
            p = subprocess.run([sys.executable, "-IB", str(Path(__file__).resolve()),
                                str(args.root.resolve()), "--single", name],
                               capture_output=True, text=True, timeout=15)
            if p.stderr:
                raise RuntimeError(f"{name} could not run: {p.stderr[-500:]}")
            grades[suite][name] = p.returncode == 0
    print(json.dumps(grades, sort_keys=True))
    return 0 if all(v for suite in grades.values() for v in suite.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
