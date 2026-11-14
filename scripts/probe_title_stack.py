#!/usr/bin/env python3
"""Check adapter title restoration in an owned, isolated hc core."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import uuid

with tempfile.TemporaryDirectory(prefix='ph-title-') as directory:
    root = Path(directory)
    env = {key:value for key,value in os.environ.items() if key in ('PATH','LANG','SHELL','TMPDIR')}
    env.update(HOME=str(root), HC_SESSION='ph-title-' + uuid.uuid4().hex[:10], HC_SOCKET=str(root/'core.sock'))
    for kind in ('CONFIG','DATA','STATE','CACHE'):
        env['XDG_' + kind + '_HOME'] = str(root/kind.lower())
    def hc(*args):
        result = subprocess.run(['hc',*args],env=env,capture_output=True,text=True,timeout=15,check=True)
        return json.loads(result.stdout) if result.stdout.strip() else None
    address = None
    try:
        import sys
        repo = str(Path(__file__).resolve().parents[1])
        command = ("import os,sys,time; sys.path.insert(0," + repr(repo) + "); "
                   "from polytoken_herdr.stream import SerializedOutput; "
                   "os.write(1,b'\\x1b]0;shell-title\\x07'); time.sleep(.1); "
                   "out=SerializedOutput(sys.stdout.buffer); out.start(dict(os.environ)); "
                   "out.feed(b'\\x1b]0;agent-title\\x07'); input(); out.finish(); input()")
        record = hc('run','--bg','--','python3','-c',command)
        address = record['address']
        hc('wait',address,'--output','agent-title') if False else None
        # A command-line readiness probe is bounded and does not send user decisions.
        def title(): return hc('get',address,'--json').get('title')
        import time
        deadline = time.monotonic()+5
        while title() != 'agent-title' and time.monotonic()<deadline: time.sleep(0.02)
        assert title() == 'agent-title', title()
        hc('keys',address,'enter')
        deadline = time.monotonic()+5
        while title() != 'shell-title' and time.monotonic()<deadline: time.sleep(0.02)
        assert title() == 'shell-title', title()
        print('PASS: hc restores the saved shell title after native agent title output')
    finally:
        if address:
            subprocess.run(['hc','kill',address],env=env,capture_output=True,timeout=10)
        subprocess.run(['hc','server','stop'],env=env,capture_output=True,timeout=10)
