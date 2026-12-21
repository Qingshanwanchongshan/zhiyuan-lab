"""After git lfs pull, verify and assemble the deployable OneThinker GGUF files."""
import hashlib,json
from pathlib import Path
root=Path(__file__).resolve().parent
for item in json.loads((root/'manifest.json').read_text()):
    target=root/item['name']; temp=target.with_suffix('.tmp'); full=hashlib.sha256()
    try:
        with temp.open('wb') as output:
            for part in item['parts']:
                digest=hashlib.sha256(); count=0
                with (root/part['name']).open('rb') as source:
                    while data:=source.read(8*1024*1024):
                        digest.update(data); full.update(data); count+=len(data); output.write(data)
                if count!=part['size'] or digest.hexdigest()!=part['sha256']:
                    raise ValueError('Missing or invalid LFS part: '+part['name'])
        if full.hexdigest()!=item['sha256']: raise ValueError('Model checksum mismatch')
        temp.replace(target); print('Verified:',target)
    finally: temp.unlink(missing_ok=True)
