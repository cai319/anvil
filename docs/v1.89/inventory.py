"""Run at repository root against a git commit, without reading local edits."""
from pathlib import Path
from collections import Counter
import subprocess, csv, sys, tarfile
rev=subprocess.check_output(['git','rev-parse',sys.argv[1] if len(sys.argv)>1 else 'HEAD'],text=True).strip()
out=Path(sys.argv[2]) if len(sys.argv)>2 else Path.cwd()
out.mkdir(parents=True,exist_ok=True)
def group(path):
 p=Path(path)
 if not path.startswith(('dev/backend/','dev/agentcli/','dev/frontend/src/')) or p.suffix not in ('.py','.ts','.tsx','.css'):return '-'
 if path.startswith('dev/frontend/'):
  if '.test.' in path or '.generated.' in path or p.name in ('testUtils.ts','statusVocabulary.ts','schema.d.ts'):return '-'
  if p.suffix=='.css':return 'CSS'
  if '/features/' in path:return 'UI/'+p.parts[4]
  return 'UI/core'
 if path.startswith('dev/agentcli/'):return 'CLI'
 if '/services/' in path:
  for key,prefixes in [('context',('context','working_set','session_slot','prompt')),('evidence',('evidence','deliver','remediation','artifact','acceptance','check_')),('workflow',('workflow','dispatch','slice','cycle','loop','readiness','canonical_steps','execution','step_','rework')),('task',('task','clarif','brief','board','inbox','human','decision','mention','delegat','role_','use_cases')),('runtime',('run','sandbox','daemon','retry','failure','lease','durable','runtime')),('knowledge',('lesson','knowledge','rsi','eval','experience'))]:
   if p.parts[4].startswith(prefixes):return 'S/'+key
  return 'S/other'
 if '/db/' in path:return 'DB'
 if '/anvil/api' in path or p.name=='schemas.py':return 'HTTP'
 return 'backend/core'
rows=[];totals=Counter();nonempty=0
with subprocess.Popen(['git','archive',rev],stdout=subprocess.PIPE) as proc:
 with tarfile.open(fileobj=proc.stdout,mode='r|') as tar:
  for file in tar:
   if file.isdir():continue
   data=tar.extractfile(file).read() if file.isfile() else b''
   name=file.name;g=group(name)
   try: n=len(data.decode().splitlines()) if b'\x00' not in data else None
   except UnicodeDecodeError:n=None
   rows.append((name,g,n,len(data)))
   if g!='-':
    totals[g]+=n
    nonempty+=sum(bool(line.strip()) for line in data.decode().splitlines())
 assert proc.wait()==0
with (out/'inventory.csv').open('w',encoding='utf-8-sig') as stream:
 writer=csv.writer(stream,lineterminator='\n');writer.writerow(['path','scope','physical_lines','bytes']);writer.writerows(rows)
print(rev,len(rows),sum(g!='-' for _,g,_,_ in rows),sum(totals.values()))
print("nonempty production lines",nonempty)
print(totals.most_common())
print(sorted([(n,name) for name,g,n,_ in rows if g!='-'],reverse=True)[:12])
