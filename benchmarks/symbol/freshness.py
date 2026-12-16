"""Run native opt-in tool controls independently of frozen retrieval scores."""
import sys, tempfile
from pathlib import Path
from bench import Session
from fixtures import SYN

def check(exe):
    calls = []
    with tempfile.TemporaryDirectory() as work, Session(exe, "seeded") as client:
        root = Path(work, "fresh")
        root.mkdir()
        path = root / "order.py"
        source = SYN["shop/models.py"]
        path.write_text(source)
        def lookup(expected, name="save", file="order.py", handle=None):
            args = dict(path=str(root), file=file, symbol=name, token_budget=2000)
            if handle is not None:
                args["handle"] = handle
            reply, counts = client.call("resolve_python_symbol", args)
            out = reply["structuredContent"]
            assert out["status"] == expected, (expected, out["status"])
            if expected != "resolved":
                assert out["context"] == []
            if expected in ("stale", "unavailable"):
                assert out["choices"] == []
            calls.append(counts)
            return out
        ambiguous = lookup("ambiguous")
        opts = {c["qualified_name"]: c for c in ambiguous["choices"]}
        assert set(opts) == {"save","Invoice.save","Order.save"}
        handle = opts["Invoice.save"]["handle"]
        assert handle != opts["Order.save"]["handle"]
        chosen = lookup("resolved",handle=handle)
        assert chosen["context"][0]["lines"] == "2-3"
        lookup("stale",name="Order.save",handle=handle)
        path.write_text(source.replace("identifier", "product_id"))
        assert path.stat().st_size == len(source.encode())
        lookup("stale",handle=handle)
        current = lookup("resolved",name="Invoice.save")
        assert "product_id" in current["context"][0]["content"]
        active = current["choices"][0]["handle"]
        moved = root / "moved.py"
        path.rename(moved)
        lookup("unavailable",handle=active)
        lookup("stale",file="moved.py",handle=active)
        path.symlink_to(moved)
        lookup("unavailable",handle=active)
        path.unlink()
        moved.unlink()
        lookup("unavailable",file="moved.py")
        path.write_text(source)
        (root / ".git").mkdir()
        (root / ".gitignore").write_text("order.py\n")
        lookup("unavailable",handle=handle)
    print("freshness/handle controls passed:",len(calls),"MCP calls")

if __name__ == "__main__":
    check(sys.argv[1])
