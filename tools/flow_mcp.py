"""Reel Studio Flow's tools for Claude: a tiny MCP server (stdio, JSON-RPC, one message per line). Python only.

The app starts this for each Claude step (describe clips, organise the folder, read a reel, build a reel). Each tool
call goes to the running app (FLOW_URL /api/flow/call), which does the work for that step (FLOW_TOKEN).
"""
import json, os, sys, urllib.request

URL, TOKEN = os.environ.get('FLOW_URL', 'http://127.0.0.1:8790'), os.environ.get('FLOW_TOKEN', '')
sys.stdin.reconfigure(encoding='utf-8')
sys.stdout.reconfigure(encoding='utf-8', newline='\n')


def app(path, body):
    req = urllib.request.Request(URL + path, data=json.dumps(body).encode('utf-8'), headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.loads(r.read().decode('utf-8'))


def reply(mid, result=None, error=None):
    msg = {'jsonrpc': '2.0', 'id': mid}
    msg['error' if error else 'result'] = {'code': -32000, 'message': error} if error else result
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + '\n')
    sys.stdout.flush()


for line in sys.stdin:
    try:
        m = json.loads(line)
    except ValueError:
        continue
    mid, meth = m.get('id'), m.get('method', '')
    if mid is None:
        continue
    try:
        if meth == 'initialize':
            reply(mid, {'protocolVersion': (m.get('params') or {}).get('protocolVersion', '2025-06-18'),
                        'capabilities': {'tools': {}}, 'serverInfo': {'name': 'reel-studio-flow', 'version': '1.0'}})
        elif meth == 'tools/list':
            reply(mid, {'tools': app('/api/flow/tools', {'token': TOKEN})['tools']})
        elif meth == 'tools/call':
            pr = m.get('params') or {}
            r = app('/api/flow/call', {'token': TOKEN, 'name': pr.get('name'), 'args': pr.get('arguments') or {}})
            reply(mid, {'content': r.get('content') or [{'type': 'text', 'text': r.get('error', '')}], 'isError': bool(r.get('error'))})
        elif meth == 'ping':
            reply(mid, {})
        else:
            reply(mid, error='Unknown method ' + meth)
    except Exception as e:
        reply(mid, {'content': [{'type': 'text', 'text': f'The app could not do that: {e}'}], 'isError': True})
