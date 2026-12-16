"""Build a read-only Python file-local symbol lookup development corpus. Never imports targets."""
from pathlib import Path
import ast, collections, hashlib, json, tarfile, os, sys, re

SEED = "symbol-lookup-20261216-v1"
PINS = {
    'click': ('011b9f9d190c71310264e6c54bae6259f5e38a9f', 'f9d07d80d31ca517ffd415c7f46650af42c41b93ffb61d9906bb712829d251dc', ['src/click/core.py', 'src/click/types.py', 'src/click/utils.py']),
    'flask': ('7ee9ceb71e868944a46e1ff00b506772a53a4f1d', 'b1a4c83b7d12981b81e5f8d2028a73eacfbd153f4e425504c254a6f177b99997', ['src/flask/ctx.py','src/flask/sessions.py','src/flask/blueprints.py']),
    'requests': ('22623bd8c265b78b161542663ee980738441c307', 'd15dfee1539ca385122a041c8a91f7c04785063fa7ceeed054f8465ee57cbfb6', ['requests/auth.py','requests/models.py','requests/sessions.py'])
}
SYN = {
    'shop/models.py': '''class Invoice:
    def save(self):
        return self.identifier


class Order:
    def save(self):
        return self.identifier


class Shipment:
    @staticmethod
    async def create(number):
        return str(number)


class Envelope:
    class State:
        def reset(self):
            return None


class Ledger:
    @property
    def amount(self):
        return self._amount

    @amount.setter
    def amount(self, value):
        self._amount = value


def save():
    return False


def calculate(amount):
    def add_tax():
        return amount + 10

    return add_tax()


def shadowed():
    return "first"


def shadowed():
    return "second"
''',
    'shop/external.py': '''class Invoice:
    def save(self):
        return "other module"
''',
    'shop/typed.py': '''from typing import overload

@overload
def convert(value: str) -> bytes: ...

@overload
def convert(value: bytes) -> str: ...

def convert(value):
    return value
''',
    'shop/large.py': 'class Report:\n    def render(self):\n' + ''.join(f'        self.section_{n} = {n}\n' for n in range(340)) + '        return self\n',
    'shop/helpers.py': '''def pending():
    return "abandoned"
'''
}

def sha(b): return hashlib.sha256(b).hexdigest()

def declarations(source):
    def visit(node, parents):
        typ = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        if isinstance(node, typ):
            name = ".".join(parents + [node.name])
            start = min([node.lineno] + [d.lineno for d in node.decorator_list])
            if not isinstance(node, ast.ClassDef):
                yield name, start, node.end_lineno
            parents = parents + [node.name]
        for child in ast.iter_child_nodes(node):
            yield from visit(child, parents)
    return list(visit(ast.parse(source), []))

def load(archives):
    projects = {'seeded':SYN}
    for project, (rev, expected, paths) in PINS.items():
        file = archives / (rev+'.tgz')
        if sha(file.read_bytes()) != expected: raise ValueError(file)
        with tarfile.open(file) as tar:
            files = {}
            for path in paths:
                info = tar.getmember(f'{project}-{rev}/{path}')
                if not info.isfile() or info.size > 512*1024: raise ValueError(path)
                files[path] = tar.extractfile(info).read().decode('utf-8')
            projects[project] = files
    return projects

def freeze(projects):
    tasks = []
    for proj, files in projects.items():
        for file, source in sorted(files.items()):
            symbols = declarations(source)
            def add(kind, prompt, matches):
                tasks.append(dict(project=proj, file=file, kind=kind, query=prompt,
                                  targets=[list(m) for m in matches]))
            if proj=='seeded':
                if file=='shop/models.py':
                    for query in ['Invoice.save','Order.save','Shipment.create','Envelope.State.reset','calculate.add_tax','save','Ledger.amount','shadowed','Other.save']:
                        hits = [s for s in symbols if (s[0] if '.' in query else s[0].split('.')[-1])==query]
                        add('seed' if len(hits)==1 else 'ambiguous' if hits else 'missing',query,hits)
                elif file=='shop/typed.py': add('ambiguous','convert',symbols)
                elif file=='shop/large.py': add('long','Report.render',symbols)
            else:
                counts = collections.Counter(s[0] for s in symbols)
                eligible = [s for s in symbols if s[0].count('.')==1 and counts[s[0]]==1 and not s[0].split('.')[-1].startswith('_') and 2<=s[2]-s[1]+1<=80]
                eligible.sort(key=lambda x:sha(f'{SEED}/{proj}/{file}/{x[0]}'.encode()))
                for match in eligible[:3]:
                    add('qualified', match[0], [match])
    for project,file,prompt in [
        ('click','src/click/core.py','How are command line arguments processed?'),
        ('flask','src/flask/sessions.py','How is session data persisted?'),
        ('requests','requests/models.py','How is the request body encoded?')]:
        tasks.append(dict(project=project,file=file,kind='unanchored',query=prompt,targets=[]))
    return dict(
        seed=SEED, budgets=[2000,8000], tasks=tasks,
        fingerprints={p:{f:sha(s.encode()) for f,s in files.items()} for p,files in projects.items()})

def write_root(root,projects):
    root.mkdir(parents=True,exist_ok=False)
    for p,files in projects.items():
        for f,s in files.items():
            file=root/p/f
            file.parent.mkdir(exist_ok=True,parents=True)
            file.write_text(s)
            os.utime(file,(1577836800,1577836800))
            file.chmod(0o444)

if __name__ == '__main__':
    data = load(Path(sys.argv[1]))
    frozen = freeze(data)
    write_root(Path(sys.argv[2]),data)
    print(json.dumps(frozen,sort_keys=True,indent=2))
