from pathlib import Path
import hashlib, subprocess, tempfile, zipfile
from PyInstaller.archive.readers import CArchiveReader
root=Path(__file__).resolve().parents[1]
exe=root/'dist'/'Crazy-v13.18-CJ.exe'
with tempfile.TemporaryDirectory(dir=root/'build') as td:
    for flag in ('--self-test','--smoke-test'):
        result=subprocess.run([str(exe),flag,'--data-dir',td,'--no-shell'],timeout=150)
        if result.returncode:raise SystemExit(f'{flag}: {result.returncode}')
        print(flag, 'passed', flush=True)
reader=CArchiveReader(str(exe))
assets=[n for n in reader.toc if n.replace('\\','/').startswith('assets/local-preview/') and n.endswith('.gif')]
assert len(assets)==12, assets
assert not any(x in n.casefold() for n in reader.toc for x in ('yaoshui','药水','owner_template'))
output=root/'dist'/'Crazy-v13.18-CJ-Windows.zip'
files=[exe,root/'README.md',root/'PRIVACY.md',root/'LICENSE',root/'THIRD_PARTY_NOTICES.txt']
with zipfile.ZipFile(output,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=5) as z:
    for path in files:z.write(path,path.name)
with zipfile.ZipFile(output) as z:
    assert z.testzip() is None
    assert hashlib.sha256(z.read(exe.name)).digest()==hashlib.sha256(exe.read_bytes()).digest()
print('12 GIF; ZIP integrity and exe hash passed:', output, flush=True)
