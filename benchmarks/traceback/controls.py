"""Authored controls, intentionally not pooled with natural tasks."""

import tempfile
from pathlib import Path

fn = "@track\ndef charge(x):\n    return x + 1\n"
mod = "from bill import charge as pay"


def cases():
    with tempfile.TemporaryDirectory(prefix="trace-controls-") as tmp:

        def make(
            name,
            stmt=mod,
            expr="pay(2)",
            extra=None,
            args=None,
            expect=None,
            reported=None,
            sig="",
            body="",
            symlink=False,
        ):
            root = Path(tmp, name)
            text = f"{stmt}\n\ndef run({sig}):\n{body}    return {expr}\n"
            for p, t in ({"run.py": text, "bill.py": fn} | (extra or {})).items():
                dest = root / p
                dest.parent.mkdir(parents=True, exist_ok=True)
                if t is not None:
                    dest.write_text(t)
            if symlink:
                (root / "bill.py").symlink_to(root / "real.py")
            line = len(text.splitlines())
            diag = f'File "run.py", line {line}, in run\n    return {reported or expr}'
            return dict(
                id=name,
                repo="controls",
                kind="control",
                root=root,
                path="run.py",
                line=line,
                error_text=diag,
                args=args or {},
                gold=(expect, 1, 3) if expect else None,
                caller="authored",
                callee="positive" if expect else "abstain",
                method="." in expr,
            )

        yield make("literal", "from bill import charge", "charge(2)", expect="bill.py")
        yield make("alias", expect="bill.py")
        yield make("module", "import bill as b", "b.charge(2)", expect="bill.py")
        yield make(
            "re_export",
            "from api import charge as pay",
            extra={"src/api/__init__.py": "from .core import charge\n", "src/api/core.py": fn},
            expect="src/api/core.py",
        )
        yield make("shadow_arg", sig="pay")
        yield make("shadow_local", body="    pay = substitute\n")
        yield make(
            "duplicate_import",
            stmt=mod + "\nfrom counter import pay",
            extra={"counter.py": "def pay(z): return z\n"},
        )
        yield make("two_calls", expr="pay(2) + pay(3)")
        yield make("duplicate_body", extra={"bill.py": fn + fn})
        yield make("overlap", extra={"src/bill.py": fn})
        yield make("unavailable", extra={"bill.py": None})
        yield make("stale", reported="pay(8)")
        yield make("limit", args={"max_files": 1})
        yield make("scope", args={"scope": "run.py"})
        yield make("ignored", extra={".ignore": "bill.py\n"})
        yield make("symlink", extra={"bill.py": None, "real.py": fn}, symlink=True)
        yield make("dynamic", stmt="import bill", expr="getattr(bill, name)(3)")
        yield make("wildcard", stmt="from bill import *", expr="charge(3)")
        yield make("conditional", stmt="if feature_flag:\n    " + mod)
        yield make(
            "oversized",
            extra={"bill.py": "def charge(x):\n" + ("    x += 1\n" * 2300) + "    return x\n"},
        )
