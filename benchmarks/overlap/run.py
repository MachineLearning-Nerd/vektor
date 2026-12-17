from pathlib import Path
import hashlib, subprocess, sys, tempfile
# Native source-slice runner; invoke with the checkout and the exact cached
# tiktoken-rs rlib from its Cargo.lock/toolchain. No runtime changes or network.
root=Path(sys.argv[1]).resolve()
rlib=Path(sys.argv[2]).resolve()
rustc=sys.argv[3]
src=root/'src'
files=['context/rendered.rs','context/dedup.rs','context/types.rs','context/budget.rs','search/hybrid.rs']
pins={"context/rendered.rs":"7ed7a7bd65539884d5bc6ca7d95eae98095c4135","context/dedup.rs":"f61a0cd320b629ca759ae63b2e339ddd16551dac","context/types.rs":"5eab79815de4ac3911c41f26b40e8a30b3ee45e5","context/budget.rs":"8171492be5058bdd6141923a42e9029a624b7944","search/hybrid.rs":"1b77e97e0df280ba1afef108dfecfbb62ca6ae7a"}
for path,expected in pins.items():
    b=(src/path).read_bytes(); got=hashlib.sha1(b"blob "+str(len(b)).encode()+b"\0"+b).hexdigest()
    if got!=expected: raise SystemExit(f"source mismatch: {path}")
with tempfile.TemporaryDirectory(prefix='overlap-harness-') as td:
    t=Path(td)
    def rustpath(s):
        return 'r#"'+str(s)+'"#'
    def read(p): return (src/p).read_text()
    actual=(read(files[0])+'\n#[cfg(test)] #[path = '+rustpath(root/'benchmarks/overlap/probe.rs')+'] mod overlap_probe;\n')
    (t/'rendered.rs').write_text(actual)
    # Keep exactly its attributes and fields, not the preceding Rust items.
    h=read(files[-1]); start=h.rindex('#[derive(',0,h.index('struct HybridResult')); end=h.index('\n}',h.index('struct HybridResult'))+2
    (t/'hybrid.rs').write_text(h[start:end])
    harness='''#![allow(dead_code, unused_imports)]
mod error { #[derive(Debug)] pub enum VektorError { Embedding(String) } pub type Result<T>=std::result::Result<T,VektorError>; }
mod search { #[path = PATH_H] pub mod hybrid; }
mod context {
    #[path = PATH_T] pub(crate) mod types;
    #[path = PATH_D] pub(crate) mod dedup;
    #[path = PATH_B] pub(crate) mod budget;
    #[path = PATH_R] pub(crate) mod rendered;
}
'''
    for x,y in [('H',t/'hybrid.rs'),('T',src/files[2]),('D',src/files[1]),('B',src/files[3]),('R',t/'rendered.rs')]: harness=harness.replace('PATH_'+x,rustpath(y))
    (t/'h.rs').write_text(harness)
    subprocess.run([rustc,'--test','--edition=2024',str(t/'h.rs'),'--extern','tiktoken_rs='+str(rlib),'-L','dependency='+str(rlib.parent),'-C','debuginfo=0','-o',str(t/'tests')],check=True)
    subprocess.run([str(t/'tests'),'--nocapture','--test-threads=1'],check=True)
