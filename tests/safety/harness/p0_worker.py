import json
import os
import sys
from pathlib import Path
from p0_support import TODAY,P0Remote
from runspector import paths,plan
from runspector.store import Store

root=Path(sys.argv[1]);data=json.loads((root/'case.json').read_text())
os.environ['RUNSPECTOR_HOME']=data['home'];paths.today=lambda:TODAY
store=Store(data['database'])
remote=P0Remote(root,sys.argv[2] if len(sys.argv)>2 else None)
result=plan.apply(store,remote,data['proposal'],today=TODAY,authorization=data['authorization'])
print(json.dumps(result,default=str))
