"""Build and exercise an unsigned archive on its native runner (Python 3.12)."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile


BGE = "BAAI/bge-small-en-v1.5"
BGE_HASHES = {
    "onnx/model.onnx": "828e1496d7fabb79cfa4dcd84fa38625c0d3d21da474a00f08db0f559940cf35",
    "tokenizer.json": "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
}


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def label(version, sha):
    if os.environ["GITHUB_EVENT_NAME"] == "push":
        check(os.environ["GITHUB_REF"] == f"refs/tags/v{version}", "Tag must match Cargo version")
        return f"v{version}"
    check(os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch", "Unexpected release trigger")
    return f"manual-dry-run-{sha[:12]}"


def package(source, dist, windows):
    extension = ".zip" if windows else ".tar.gz"
    path = dist / (source.name + extension)
    if windows:
        with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED) as archive:
            for item in source.iterdir():
                archive.write(item, f"{source.name}/{item.name}")
    else:
        with tarfile.open(path, "x:gz") as archive:
            for item in source.iterdir():
                archive.add(item, f"{source.name}/{item.name}", recursive=False)
    path.with_suffix(path.suffix + ".sha256").write_bytes(f"{digest(path)}  {path.name}\n".encode())
    return path


def unpack(path, source, dest):
    sidecar = path.with_suffix(path.suffix + ".sha256")
    check(sidecar.read_bytes() == f"{digest(path)}  {path.name}\n".encode(), "Checksum mismatch")
    expected = sorted(f"{source.name}/{item.name}" for item in source.iterdir())
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as archive:
            check(sorted(archive.namelist()) == expected, "Unexpected ZIP member")
            archive.extractall(dest)
    else:
        with tarfile.open(path) as archive:
            check(sorted(archive.getnames()) == expected, "Unexpected tar member")
            check(all(item.isfile() for item in archive), "Expected regular files")
            archive.extractall(dest, filter="data")
    for item in source.iterdir():
        check(digest(dest / source.name / item.name) == digest(item), f"Corrupt {item.name}")


def smoke_mcp(binary, project, env):
    command = [binary, "serve", "--transport", "stdio"]
    with subprocess.Popen(command, cwd=project, env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True, encoding="utf-8") as proc:
        def rpc(method, params, number=None):
            payload = dict(jsonrpc="2.0", method=method, params=params)
            if number is not None:
                payload["id"] = number
            print(json.dumps(payload), file=proc.stdin, flush=True)
            if number is not None:
                response = json.loads(proc.stdout.readline())
                check(response.get("id") == number and "result" in response, method)
                return response["result"]

        try:
            rpc("initialize", dict(protocolVersion="2024-11-05", capabilities={},
                                   clientInfo=dict(name="release-smoke", version="1")), 1)
            rpc("notifications/initialized", {})
            tools = {tool["name"] for tool in rpc("tools/list", {}, 2)["tools"]}

            def call(number, name, **args):
                check(name in tools, f"Missing MCP tool {name}")
                params = dict(name=name, arguments=dict(path=str(project), **args))
                result = rpc("tools/call", params, number)
                data = result["structuredContent"]
                check(not result.get("isError") and data.get("status") != "error", name)
                return data

            index = call(3, "index_codebase")
            check(index["files"] == 1 and not index["failed"] and index["embeddings"] > 0, "Index failed")
            hit = call(4, "search_code", query="billingneedle", mode="semantic")
            check(hit["results"][0]["file"] == "bill.py", "Semantic search failed")
            prompt = call(5, "get_context_for_prompt", query="billingneedle")
            check(prompt["context"][0]["file"] == "bill.py" and prompt["metadata"]["index_status"] == "full",
                  "Missing indexed context")
            failure = call(6, "get_context_for_error", error_text="bill.py:2: AssertionError")
            check(failure["context"][0]["anchor_line"] == 2, "Missing failure context")
            symbol = call(7, "resolve_python_symbol", file="bill.py", symbol="billingneedle")
            check(symbol["status"] == "resolved" and symbol["context"][0]["lines"] == "1-2",
                  "Incorrect declaration")
            proc.stdin.close()
            check(proc.wait(timeout=30) == 0, "MCP did not exit cleanly")
        finally:
            if proc.poll() is None:
                proc.kill()


def smoke(binary, version, home):
    project = home / "fixture"
    project.mkdir()
    (project / "bill.py").write_bytes(b"def billingneedle(amount):\n    return amount * 2\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("VEKTOR")}
    env.update(HOME=str(home), USERPROFILE=str(home), VEKTOR__INDEX__DATA_DIR=str(home / "data"),
               VEKTOR__EMBEDDING__BACKEND="onnx", VEKTOR__EMBEDDING__ONNX_MODEL=BGE)

    def run(*args):
        return subprocess.check_output([binary, *args], cwd=project, env=env, timeout=240, text=True)

    check(run("--version").strip() == f"vektor {version}", "Wrong binary version")
    run("--help")
    run("init", "--dry-run")
    check("billingneedle" in run("index", "--dump-chunks", str(project)), "Chunker failed")
    run("models", "download", "--lite")
    for name, expected in BGE_HASHES.items():
        path = home / "data" / "models" / BGE.replace("/", "--") / name
        check(digest(path) == expected, f"Review changed BGE {name} before use")
    smoke_mcp(binary, project, env)


def main(target):
    host = subprocess.check_output(["rustc", "-vV"], text=True).splitlines()
    check(f"host: {target}" in host, "Expected a native build")
    command = ["cargo", "metadata", "--locked", "--format-version=1"]
    metadata = json.loads(subprocess.check_output(command))
    root = next(p for p in metadata["packages"] if p["id"] == metadata["resolve"]["root"])
    version, sha = root["version"], os.environ["GITHUB_SHA"]
    name = f"vektor-{label(version, sha)}-{target}"
    binary = "vektor.exe" if os.name == "nt" else "vektor"
    dist = Path("dist")
    dist.mkdir()
    with tempfile.TemporaryDirectory() as directory:
        home = Path(directory).resolve()
        source = home / name
        source.mkdir()
        shutil.copy(Path("target") / target / "release" / binary, source)
        for item in ("README.md", "LICENSE"):
            shutil.copy(item, source)
        inventory = [{k: p[k] for k in ("name", "version", "license")} for p in metadata["packages"]]
        provenance = dict(builder="github-actions", target=target, commit=sha, artifact="vektor", version=version)
        for filename, data in [("sbom-cargo-metadata.json", inventory), ("provenance.json", provenance)]:
            (source / filename).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        archive = package(source, dist, os.name == "nt")
        unpack(archive, source, home / "unpacked")
        smoke(home / "unpacked" / name / binary, version, home)
        print(f"Verified {archive}: SHA-256, contents, CLI, BGE index and five MCP calls")


if __name__ == "__main__":
    main(sys.argv[1])
