#!/usr/bin/env python3
"""Verify opt-in cleanup using a private registry and human-decided profile."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import threading
import uuid
from http.server import ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from mock_provider import Provider
from probe_profile import prepare_profile
from probe_reporter import unchanged_default
from probe_cleanup import shutdown_registry

profile = prepare_profile(str(Path.home()/'.local/share/polytoken-herdr-ui-probe'))
with unchanged_default(), tempfile.TemporaryDirectory(prefix='ph-owned-') as directory:
    root=Path(directory)
    env={k:v for k,v in os.environ.items() if k in ('PATH','LANG','SHELL','TMPDIR')}
    env.update(HOME=str(profile),TERM='xterm-256color',HC_SESSION='ph-owned-'+uuid.uuid4().hex[:12],HC_SOCKET=str(root/'core.sock'))
    for kind in ('CONFIG','DATA','CACHE','STATE'):
        env['XDG_'+kind+'_HOME']=str(profile/kind.lower())
    server=ThreadingHTTPServer(('127.0.0.1',0),Provider)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    def hc(*args,check=True):
        return subprocess.run(['hc',*args],env=env,capture_output=True,text=True,timeout=30,check=check)
    try:
        config=json.loads((ROOT/'tests/fixtures/polytoken/config.json').read_text())
        config['updates']={'automatic_check':False}
        config['providers']['local-probe']['url']=f'http://127.0.0.1:{server.server_port}/v1'
        config_dir=Path(env['XDG_CONFIG_HOME'])/'polytoken';config_dir.mkdir(parents=True,exist_ok=True)
        (config_dir/'config.json').write_text(json.dumps(config))
        hc('server','start')
        hc('run','--bg','--name','owned-probe','--cwd',str(root),'/bin/sh')
        command=[sys.executable,str(ROOT/'polytoken_herdr/entry.py'),'run','--global','--sessions-dir',str(root/'sessions'),'--storage','explicit','--reap-owned-on-exit','--model','local-probe','--prompt','Reply OK']
        hc('send','owned-probe',shlex.join(command))
        hc('wait','owned-probe','--timeout','15')
        record=json.loads(hc('get','owned-probe','--json').stdout)
        assert record.get('status')=={'app':'polytoken','state':'idle'}, (record.get('status'), hc('read','owned-probe').stdout[-3000:])
        identifier=record['labels']['polytoken.session']
        hc('send','owned-probe','/detach','--if','idle')
        # Public liveness listing is the actual acceptance check; stop the shell
        # only after exact-session disappearance, never use default-registry reap.
        import time
        deadline=time.monotonic()+15
        while True:
            result=subprocess.run(['polytoken','sessions','--all','--sessions-dir',str(root/'sessions'),'--format','json'],env=env,capture_output=True,text=True,timeout=10,check=True)
            rows=json.loads(result.stdout)
            if not any(r['session_id']==identifier and r.get('is_live') for r in rows):break
            if time.monotonic()>deadline:raise AssertionError('owned daemon remained live after TUI detach')
            time.sleep(.1)
        assert any(r['session_id']==identifier for r in rows),'retained history missing'
        print('PASS: exact owned daemon stopped after TUI detach; history retained',identifier)

        # Continue that stopped session through a second owned TUI. The exact
        # no-attach result must identify the newly started daemon, which is
        # then strictly attached and reaped on ordinary detach.
        hc('run','--bg','--name','owned-continue-probe','--cwd',str(root),'/bin/sh')
        continued=[sys.executable,str(ROOT/'polytoken_herdr/entry.py'),'run','--global',
                   '--sessions-dir',str(root/'sessions'),'--storage','explicit',
                   '--reap-owned-on-exit','--continue',identifier]
        hc('send','owned-continue-probe',shlex.join(continued))
        hc('wait','owned-continue-probe','--timeout','15')
        continued_record=json.loads(hc('get','owned-continue-probe','--json').stdout)
        assert continued_record.get('status')=={'app':'polytoken','state':'idle'},continued_record.get('status')
        assert continued_record['labels']['polytoken.session']==identifier
        hc('send','owned-continue-probe','/detach','--if','idle')
        deadline=time.monotonic()+15
        while True:
            result=subprocess.run(['polytoken','sessions','--all','--sessions-dir',str(root/'sessions'),'--format','json'],env=env,capture_output=True,text=True,timeout=10,check=True)
            rows=json.loads(result.stdout)
            if not any(r['session_id']==identifier and r.get('is_live') for r in rows):break
            if time.monotonic()>deadline:raise AssertionError('continued owned daemon remained live after TUI detach')
            time.sleep(.1)
        assert any(r['session_id']==identifier for r in rows),'continued history missing'
        print('PASS: stopped continuation daemon stopped after TUI detach; history retained',identifier)
    finally:
        hc('kill','owned-probe',check=False)
        shutdown_registry(root/'sessions',env)
        hc('server','stop',check=False)
        server.shutdown();server.server_close()
