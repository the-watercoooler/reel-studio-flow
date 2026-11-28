"""Reel Studio's tools for Claude, as a tiny MCP server (stdio, JSON-RPC, one message per line). Python only, no packages.

Reel Studio's chat starts this for every message. Each tool call is passed on to the running Reel Studio
(REEL_URL /api/agent), which changes the open reel and shows the change in the editor straight away.
"""
import json, os, sys, urllib.request

URL, TURN = os.environ.get('REEL_URL', 'http://127.0.0.1:8777'), os.environ.get('REEL_TURN', '')
sys.stdin.reconfigure(encoding='utf-8')
sys.stdout.reconfigure(encoding='utf-8', newline='\n')


def studio(path, body=None):
    req = urllib.request.Request(URL + path, data=None if body is None else json.dumps(body).encode('utf-8'),
                                 headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read().decode('utf-8'))


def reply(mid, result=None, error=None):
    msg = {'jsonrpc': '2.0', 'id': mid}
    if error:
        msg['error'] = {'code': -32000, 'message': error}
    else:
        msg['result'] = result
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + '\n')
    sys.stdout.flush()


for line in sys.stdin:
    try:
        m = json.loads(line)
    except ValueError:
        continue
    mid, meth = m.get('id'), m.get('method', '')
    if mid is None:                                   # notifications need no answer
        continue
    try:
        if meth == 'initialize':
            reply(mid, {'protocolVersion': (m.get('params') or {}).get('protocolVersion', '2025-06-18'),
                        'capabilities': {'tools': {}}, 'serverInfo': {'name': 'reel-studio', 'version': '1.0'}})
        elif meth == 'tools/list':
            reply(mid, {'tools': studio('/api/agent/tools')['tools']})
        elif meth == 'tools/call':
            pr = m.get('params') or {}
            r = studio('/api/agent', {'turn': TURN, 'name': pr.get('name'), 'args': pr.get('arguments') or {}})
            reply(mid, {'content': r.get('content') or [{'type': 'text', 'text': r.get('error', '')}], 'isError': bool(r.get('error'))})
        elif meth == 'ping':
            reply(mid, {})
        else:
            reply(mid, error='Unknown method ' + meth)
    except Exception as e:
        reply(mid, {'content': [{'type': 'text', 'text': f'Reel Studio could not do that: {e}'}], 'isError': True})
