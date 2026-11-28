"""Reel Studio Flow: the guided way to a reel.

  1. Folder       pick a footage folder. A quick local pass measures every clip; Claude (Haiku) describes them from
                  a few frames each and groups them by place, day, moment, kind of shot. Files never move: the
                  groups live in the app's library, the notes in cache
otes.
  2. Inspiration  give one or more reels you like (files, a folder, or drag them in). Claude turns each into a
                  template: its song, cuts, words, and what every shot shows.
  3. Create       Claude builds a reel for each inspiration from your sorted clips.
  4. Edit         the reel opens in the Reel Studio editor (with the chat) to tweak and export.

Claude runs as the user's own Claude Code ("claude -p") on their Claude plan, never an API key. It only gets the
tools defined here (tools/flow_mcp.py passes each call to POST /api/flow/call).
"""
import base64, csv, io, json, os, re, shutil, subprocess, sys, threading, time, traceback, uuid
from PIL import Image, ImageDraw

S = None                                      # the running studio module (bound at start)
STATE = {}
JOB = {'id': None, 'kind': None, 'state': 'idle', 'log': [], 'msg': '', 'started': 0, 'proc': []}
TOOLSETS = {}                                 # token -> {name: (schema, fn)}
LOCK = threading.Lock()
VIDEO = ('.mp4', '.mov', '.m4v')
SONG = ('.mp3', '.m4a', '.wav', '.aac', '.flac', '.ogg', '.opus', '.aif', '.aiff')


def bind(mod):
    global S
    S = mod
    load_state()
    orig = S.install_items

    def install(key, items):                    # every scan: Claude's groups become the clips' folders in the library
        return orig(key, apply_groups(key, items))
    S.install_items = install


def state_path():
    return os.path.join(S.HERE, 'flow_state.json')


def load_state():
    global STATE
    try:
        STATE = json.load(open(state_path(), encoding='utf-8'))
    except Exception:
        STATE = {}
    STATE.setdefault('folder', None)          # {path, key, name}
    STATE.setdefault('notes', {})             # rel path -> {what, place, people, shot, quality, good, tags}
    STATE.setdefault('plan', None)            # {folders: [{name, why, files}], summary}
    STATE.setdefault('sorted', None)          # {moved, at}
    STATE.setdefault('insp', [])              # [{path, key, title, state, msg}]
    STATE.setdefault('reels', [])             # [{id, name, template}]


def save_state():
    tmp = state_path() + '.tmp'
    json.dump(STATE, open(tmp, 'w', encoding='utf-8'), indent=1, ensure_ascii=False)
    os.replace(tmp, state_path())


# ------------------------------------------------------------------------------------------------ jobs and progress
def say(text, who='Flow'):
    JOB['log'].append({'t': time.strftime('%H:%M:%S'), 'who': who, 'text': str(text)})
    S.act(who, str(text)[:600], (STATE.get('folder') or {}).get('name'))


def start_job(kind, fn, *args):
    with LOCK:
        if JOB['state'] == 'running':
            raise ValueError('Something is still running. Wait for it to finish (or press Stop).')
        JOB.update(id=uuid.uuid4().hex[:8], kind=kind, state='running', log=[], msg='', started=time.time(), proc=[])

    def run():
        try:
            fn(*args)
            if JOB['state'] == 'running':
                JOB.update(state='done')
        except Exception as e:
            traceback.print_exc()
            say(f'Stopped: {e}', 'Error')
            JOB.update(state='error', msg=str(e)[:400])
        save_state()
    threading.Thread(target=run, daemon=True).start()
    return JOB['id']


def stop_job():
    for p in JOB.get('proc') or []:
        try:
            if p.poll() is None:
                p.kill()
        except Exception:
            pass
    if JOB['state'] == 'running':
        JOB.update(state='error', msg='Stopped.')
        say('Stopped by you.', 'You')


# ------------------------------------------------------------------------------------------------ Claude Code runner
def run_claude(prompt, system, tools, label='Claude', model=None, effort=None):
    """Run Claude Code once with only `tools` ({name: (description, input schema, fn(args) -> content list)})."""
    cli = S.find_claude()
    if not cli:
        raise ValueError('Claude Code is not installed on this computer. Install it, sign in once, then try again.')
    token = uuid.uuid4().hex
    TOOLSETS[token] = tools
    os.makedirs(S.CHAT_DIR, exist_ok=True)
    cfg = os.path.join(S.CHAT_DIR, f'flow_{token[:8]}.json')
    json.dump({'mcpServers': {'flow': {'type': 'stdio', 'command': sys.executable, 'args': [os.path.join(S.HERE, 'tools', 'flow_mcp.py')],
                                       'env': {'FLOW_URL': f'http://127.0.0.1:{S.PORT}', 'FLOW_TOKEN': token}}}}, open(cfg, 'w', encoding='utf-8'))
    cmd = [cli, '-p', prompt, '--output-format', 'stream-json', '--verbose', '--tools', '', '--strict-mcp-config', '--mcp-config', cfg,
           '--allowedTools', 'mcp__flow', '--setting-sources', '', '--system-prompt', system]
    if model:
        cmd += ['--model', model]
    if effort:
        cmd += ['--effort', effort]
    t0 = time.time()
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, cwd=S.CHAT_DIR,
                            env=S.claude_env(), text=True, encoding='utf-8', errors='replace')
    JOB['proc'].append(proc)
    err, final, words = [], None, []
    threading.Thread(target=lambda: err.append(proc.stderr.read()), daemon=True).start()
    try:
        for line in proc.stdout:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get('type') == 'assistant':
                for blk in (ev.get('message') or {}).get('content') or []:
                    if blk.get('type') == 'text' and blk.get('text', '').strip():
                        words.append(blk['text'].strip())
            elif ev.get('type') == 'result':
                final = ev
    finally:
        proc.wait()
        TOOLSETS.pop(token, None)
        try:
            os.remove(cfg)
        except OSError:
            pass
    if not final:
        raise RuntimeError(f"{label}: Claude stopped. " + ((err[0] if err else '') or '').strip()[-300:])
    if final.get('is_error'):
        raise RuntimeError(f"{label}: {str(final.get('result'))[:300]}")
    note_usage(label, final, time.time() - t0)
    return (words[-1] if words else '').strip()                 # Claude's closing words


USAGE = []                                    # every Claude run this session: label, seconds, tokens


def note_usage(label, final, secs):
    u = final.get('usage') or {}
    tin = u.get('input_tokens', 0) + u.get('cache_read_input_tokens', 0) + u.get('cache_creation_input_tokens', 0)
    row = {'label': label, 'secs': round(secs, 1), 'turns': final.get('num_turns'), 'in': tin, 'fresh_in': u.get('input_tokens', 0) + u.get('cache_creation_input_tokens', 0),
           'out': u.get('output_tokens', 0), 'model': ','.join((final.get('modelUsage') or {}).keys())}
    USAGE.append(row)
    S.act('Claude', f"{label}: {secs:.0f}s, {row['turns']} steps, tokens in {tin} (new {row['fresh_in']}) / out {row['out']}, {row['model']}",
          (STATE.get('folder') or {}).get('name'))


def call_tool(token, name, args):
    tools = TOOLSETS.get(token)
    if not tools or name not in tools:
        return {'error': 'That step has finished.'}
    t0 = time.time()
    try:
        out = tools[name][2](args or {})
        txt = ' '.join(c.get('text', '') if c.get('type') == 'text' else '[image]' for c in out)
        S.act('Tool', f'{name} {json.dumps(args, ensure_ascii=False)[:300]}', (STATE.get('folder') or {}).get('name'),
              [f'{int((time.time() - t0) * 1000)} ms: {txt[:300]}'])
        return {'content': out}
    except Exception as e:
        S.act('Tool', f'{name} failed: {e}', (STATE.get('folder') or {}).get('name'))
        return {'error': str(e)}


def list_tools(token):
    return [{'name': n, 'description': d, 'inputSchema': sc} for n, (d, sc, _) in (TOOLSETS.get(token) or {}).items()]


txt = lambda t: [{'type': 'text', 'text': t}]


def img(im, q=80):
    b = io.BytesIO()
    im.save(b, 'JPEG', quality=q)
    return {'type': 'image', 'data': base64.b64encode(b.getvalue()).decode(), 'mimeType': 'image/jpeg'}


# ------------------------------------------------------------------------------------------------ step 1: the folder
# Fast and light on tokens:
#   1. a local pre-pass (no Claude): frames by clip length, sharpness, light and motion measured, near-identical takes
#      grouped so only the best one is shown to Claude
#   2. describe: one Claude turn per batch, the pictures in the message itself, short one-line answers (Haiku)
#   3. group: one Claude turn over the notes, clips named by number (Sonnet)
# Nothing in the footage folder is moved or written: the groups live in the app (its library), the notes in cache\notes.
MODELS = {'describe': 'haiku', 'group': 'haiku', 'group_fix': 'sonnet', 'template': 'claude-opus-5-5', 'build': 'claude-opus-5-5'}
EFFORT = {'template': 'medium', 'build': 'medium'}   # reading a reel and building one: Opus 5.5, medium effort
TILE = 128                                    # frame size shown to Claude (long side, pixels)
SHEET_TILES = 24                              # frames per contact sheet
BATCH_SHEETS = 3                              # sheets per Claude turn
PARALLEL = 3                                  # describe turns at once


def folder_items():
    key = (STATE.get('folder') or {}).get('key')
    return sorted([c for c in S.COLL_ITEMS if c.get('col') == key], key=lambda c: (c.get('r') or '', c['p']))


def frame_times(d):
    """How many frames to look at, by clip length (the user's rule, with 2 for 3-10 s)."""
    if d < 3:
        f = [0.5]
    elif d < 10:
        f = [1 / 3, 2 / 3]
    elif d < 30:
        f = [0.25, 0.5, 0.75]
    elif d < 60:
        f = [0.125, 0.375, 0.625, 0.875]
    elif d < 180:
        f = [(i + 0.5) / 8 for i in range(8)]
    else:
        f = [(i + 0.5) / 10 for i in range(10)]
    return [round(max(0.0, min(d - 0.05, d * x)), 2) for x in f]


def scene_changes(path, d, have, n=6):
    """Long clips: the moments where the picture changes most (one tiny keyframe a second), up to n, not near `have`."""
    r = subprocess.run(['ffmpeg', '-v', 'info', '-hide_banner', '-skip_frame', 'nokey', '-i', path, '-vf', 'scale=32:32,showinfo',
                        '-fps_mode', 'passthrough', '-an', '-f', 'rawvideo', '-pix_fmt', 'gray', '-'], capture_output=True, timeout=600)
    import numpy as np
    fr = np.frombuffer(r.stdout, np.uint8)
    k = len(fr) // 1024
    ts = [float(x) for x in re.findall(rb'pts_time:([0-9.]+)', r.stderr)][:k]
    if k < 3:
        return []
    fr = fr[:k * 1024].reshape(k, 1024).astype(np.int16)
    diff = np.abs(np.diff(fr, axis=0)).mean(axis=1)
    out = []
    for i in np.argsort(-diff):
        t = ts[i + 1]
        if all(abs(t - x) > max(8.0, d / 40) for x in have + out):
            out.append(round(t, 2))
        if len(out) >= n:
            break
    return sorted(out)


def grab(path, t, side=TILE):
    r = subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{t:.2f}', '-i', path, '-frames:v', '1', '-vf',
                        f'scale={side}:{side}:force_original_aspect_ratio=decrease', '-f', 'image2pipe', '-vcodec', 'png', '-'],
                       capture_output=True, timeout=120)
    try:
        return Image.open(io.BytesIO(r.stdout)).convert('RGB')
    except Exception:
        return None


def small_source(c):
    lrf = S.lrf_path(c['id'])
    if lrf:
        return lrf
    px = os.path.join(S.PROXIES, f"{c['id']}.mp4")
    return px if os.path.exists(px) else S.src_path(c['id'])


def probe_place(path):
    """GPS from the file, when the camera wrote it (phones do; DJI Osmo usually not): 'lat, lon' or ''."""
    try:
        r = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format_tags', '-of', 'json', path], capture_output=True, text=True,
                           encoding='utf-8', errors='replace', timeout=20)
        tags = (json.loads(r.stdout or '{}').get('format') or {}).get('tags') or {}
        v = next((v for k, v in tags.items() if 'location' in k.lower() and re.match(r'^[+-]\d', str(v))), '')
        m = re.match(r'([+-]\d+\.\d+)([+-]\d+\.\d+)', v)
        return f'{float(m.group(1)):.4f}, {float(m.group(2)):.4f}' if m else ''
    except Exception:
        return ''


def measure(c):
    """Local pre-pass for one clip: its frames (saved small), sharpness, light, motion, a fingerprint, GPS."""
    import numpy as np
    fdir = os.path.join(S.CACHE, 'flow_frames')
    os.makedirs(fdir, exist_ok=True)
    full = S.src_path(c['id'])
    if c.get('kind') == 'photo':
        try:
            im = S.open_photo(c['id']); im.thumbnail((TILE, TILE)); frames, times = [im.convert('RGB')], [0.0]
        except Exception:
            frames, times = [], []
    else:
        times = frame_times(c['d'])
        if c['d'] >= 180:
            times = sorted(times + scene_changes(small_source(c), c['d'], times))
        src = small_source(c)
        frames = [grab(src, t) for t in times]
        keep = [(t, f) for t, f in zip(times, frames) if f is not None]
        times, frames = [t for t, _ in keep], [f for _, f in keep]
    paths = []
    for i, f in enumerate(frames):
        fp = os.path.join(fdir, f"{c['id']}_{i:02d}.jpg"); f.save(fp, quality=80); paths.append(fp)
    g = [np.asarray(f.convert('L').resize((64, 64)), np.float32) for f in frames]
    lap = [float((np.diff(x, 2, axis=0)[:, 1:-1] + np.diff(x, 2, axis=1)[1:-1, :]).var()) for x in g]
    light = float(np.mean([x.mean() for x in g])) if g else 0
    motion = float(np.mean([np.abs(a - b).mean() for a, b in zip(g, g[1:])])) if len(g) > 1 else 0.0
    mid = frames[len(frames) // 2].convert('L').resize((9, 8)) if frames else None
    h = 0
    if mid is not None:
        a = np.asarray(mid, np.int16)
        for bit in (a[:, 1:] > a[:, :-1]).flatten():
            h = (h << 1) | int(bit)
    return {'times': times, 'frames': paths, 'sharp': round(float(np.median(lap)) if lap else 0, 1), 'light': round(light, 1),
            'motion': round(motion, 1), 'hash': h, 'gps': '' if c.get('kind') == 'photo' else probe_place(full)}


def words_for(m, all_sharp):
    light = 'dark' if m['light'] < 45 else 'bright' if m['light'] > 200 else 'ok'
    soft = sorted(all_sharp)[len(all_sharp) // 5] if all_sharp else 0
    sharp = 'soft' if m['sharp'] < max(15, soft) else 'ok'
    mot = 'still' if m['motion'] < 6 else 'some movement' if m['motion'] < 18 else 'lots of movement'
    return light, sharp, mot


def prepass(items):
    """Measure every clip (in parallel), then mark near-identical takes filmed close together."""
    from concurrent.futures import ThreadPoolExecutor
    P = STATE.setdefault('probe', {})
    todo = [c for c in items if c['p'] not in P]
    done = 0
    with ThreadPoolExecutor(6) as ex:
        for c, m in zip(todo, ex.map(measure, todo)):
            P[c['p']] = m
            done += 1
            if done % 25 == 0:
                say(f'Looked at {done} of {len(todo)} clips (frames, sharpness, light, motion)')
    save_state()
    # near-identical takes: filmed within 3 minutes of each other, same shape, nearly the same middle frame
    dup = {}
    prev = None
    for c in items:
        m = P.get(c['p'])
        if prev and m and c.get('kind') != 'photo' and prev[0].get('kind') != 'photo' and c.get('o') == prev[0].get('o'):
            try:
                gap = abs((time.mktime(time.strptime(c['r'][:16], '%Y-%m-%dT%H:%M')) - time.mktime(time.strptime(prev[0]['r'][:16], '%Y-%m-%dT%H:%M'))))
            except Exception:
                gap = 1e9
            if gap <= 180 and bin(m['hash'] ^ prev[1]['hash']).count('1') <= 6:
                root_ = dup.get(prev[0]['p'], prev[0]['p'])
                dup[c['p']] = root_
        prev = (c, m) if m else None
    groups = {}
    for p_, r_ in dup.items():
        groups.setdefault(r_, [r_]).append(p_)
    best = {}
    for r_, ms in groups.items():                 # the sharpest take of each set is the one Claude looks at
        b = max(ms, key=lambda x: P[x]['sharp'])
        for x in ms:
            if x != b:
                best[x] = b
    STATE['dups'] = best
    save_state()
    return best


DESCRIBE_SYSTEM = """You catalogue video footage for a reel editor. You get contact sheets: every tile is labelled
"#number.frame" (frames run in time order through that clip), and a list with each clip's facts. For EVERY clip write
exactly one line, nothing else:
#number | what happens and what is in it (max 14 words) | place or setting | kind of shot | quality 1-5 | tag, tag, tag
Never guess names of people; describe them ("a woman in a white top"). Kind of shot: wide, medium, close-up, detail,
pan, tilt, walking POV, selfie, drone, timelapse, static... Quality: 1 = accidental, blurry or very shaky; 5 = a
strong reel shot. Use the measured light/sharpness/motion as a hint, but trust what you see."""


def tile_sheets(batch, nums):
    """Contact sheets of up to SHEET_TILES frames, each tile labelled #clip.frame."""
    P = STATE['probe']
    tiles = []
    for c, n in zip(batch, nums):
        for i, fp in enumerate(P[c['p']]['frames']):
            tiles.append((f'#{n}.{i + 1}', fp))
    font = S.fontfind.load('segoeuib.ttf', 13)
    sheets = []
    for s0 in range(0, len(tiles), SHEET_TILES):
        part = tiles[s0:s0 + SHEET_TILES]
        cols = min(6, len(part))
        rows = (len(part) + cols - 1) // cols
        Sx = Image.new('RGB', (cols * (TILE + 4), rows * (TILE + 18)), 'white')
        d = ImageDraw.Draw(Sx)
        for k, (lab, fp) in enumerate(part):
            x, y = (k % cols) * (TILE + 4), (k // cols) * (TILE + 18)
            try:
                im = Image.open(fp)
                Sx.paste(im, (x + (TILE - im.width) // 2, y + 16 + (TILE - im.height) // 2))
            except Exception:
                pass
            d.text((x + 2, y + 1), lab, fill='black', font=font)
        sheets.append(Sx)
    return sheets


def run_inline(text, images, system, label, model):
    """One Claude turn with the pictures inside the message (no tools, no back-and-forth). Returns its answer."""
    cli = S.find_claude()
    if not cli:
        raise ValueError('Claude Code is not installed on this computer. Install it, sign in once, then try again.')
    content = [{'type': 'text', 'text': text}]
    for im in images:
        b = io.BytesIO(); im.save(b, 'JPEG', quality=78)
        content.append({'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/jpeg', 'data': base64.b64encode(b.getvalue()).decode()}})
    msg = json.dumps({'type': 'user', 'message': {'role': 'user', 'content': content}}) + '\n'
    cmd = [cli, '-p', '--input-format', 'stream-json', '--output-format', 'stream-json', '--verbose', '--tools', '', '--strict-mcp-config',
           '--setting-sources', '', '--system-prompt', system] + (['--model', model] if model else [])
    os.makedirs(S.CHAT_DIR, exist_ok=True)
    t0 = time.time()
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=S.CHAT_DIR, env=S.claude_env(),
                            text=True, encoding='utf-8', errors='replace')
    JOB['proc'].append(proc)
    out, err = proc.communicate(msg, timeout=900)
    final = None
    for line in out.splitlines():
        if line.startswith('{') and '"result"' in line:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get('type') == 'result':
                final = ev
    if not final:
        raise RuntimeError(f'{label}: Claude stopped. ' + (err or '').strip()[-300:])
    if final.get('is_error'):
        raise RuntimeError(f"{label}: {str(final.get('result'))[:300]}")
    note_usage(label, final, time.time() - t0)
    return str(final.get('result') or '')


def describe_batch(batch, nums):
    P, items = STATE['probe'], batch
    all_sharp = [m['sharp'] for m in P.values()]
    facts = []
    for c, n in zip(items, nums):
        m = P[c['p']]
        light, sharp, mot = words_for(m, all_sharp)
        facts.append(f"#{n}: {'photo' if c.get('kind') == 'photo' else f'{c[chr(100)]:.0f}s'} {c.get('o', '')[:4]}, "
                     f"{(c.get('r') or '?')[5:16].replace('T', ' ')}, {len(m['frames'])} frames, light {light}, {sharp}, {mot}"
                     + (f", GPS {m['gps']}" if m.get('gps') else ''))
    ans = run_inline('Clips:\n' + '\n'.join(facts) + '\n\nOne line per clip, in the format given.', tile_sheets(items, nums),
                     DESCRIBE_SYSTEM, f'Describe #{nums[0]}-#{nums[-1]}', MODELS['describe'])
    got = {}
    for line in ans.splitlines():
        m_ = re.match(r'\s*#?(\d+)\s*\|(.*)', line)
        if not m_:
            continue
        parts = [x.strip() for x in m_.group(2).split('|')]
        parts += [''] * (5 - len(parts))
        q = re.search(r'\d', parts[3] or '')
        got[int(m_.group(1))] = {'what': parts[0], 'place': parts[1], 'shot': parts[2], 'quality': int(q.group()) if q else 3,
                                 'tags': [t.strip() for t in re.split(r'[,;]', parts[4]) if t.strip()][:6]}
    by = dict(zip(nums, items))
    for n, note in got.items():
        if n in by:
            STATE['notes'][by[n]['p']] = note
    save_state()
    return [n for n in nums if n not in got]


def describe_all():
    from concurrent.futures import ThreadPoolExecutor
    items = folder_items()
    num = {c['p']: i for i, c in enumerate(items, 1)}
    dups = STATE.get('dups') or {}
    todo = [c for c in items if c['p'] not in STATE['notes'] and c['p'] not in dups]
    batches, cur, frames = [], [], 0
    for c in todo:                                  # fill each Claude turn with up to BATCH_SHEETS sheets of frames
        k = len(STATE['probe'][c['p']]['frames']) or 1
        if cur and frames + k > SHEET_TILES * BATCH_SHEETS:
            batches.append(cur); cur, frames = [], 0
        cur.append(c); frames += k
    if cur:
        batches.append(cur)
    say(f"Claude describes {len(todo)} clips in {len(batches)} turn{'s' if len(batches) != 1 else ''}"
        + (f" ({len(dups)} near-identical takes copy their best take's notes)" if dups else ''))

    def one(b):
        if JOB['state'] != 'running':
            return
        left = describe_batch(b, [num[c['p']] for c in b])
        if left:
            again = [c for c in b if num[c['p']] in left]
            describe_batch(again, [num[c['p']] for c in again])
    with ThreadPoolExecutor(PARALLEL) as ex:
        list(ex.map(one, batches))
    for p_, b in dups.items():                      # near-identical takes: the best take's notes, marked
        if b in STATE['notes']:
            n = dict(STATE['notes'][b])
            n['what'] = n.get('what', '') + f' (another take of #{num.get(b, "?")})'
            n['quality'] = max(1, int(n.get('quality') or 3) - 1)
            n['dup_of'] = b
            STATE['notes'][p_] = n
    save_state()


GROUP_SYSTEM = """You organise someone's footage into groups so they can find clips fast and cut reels. You get every
clip by number with when it was filmed and short notes. Design the groups from the CONTENT, not only the clock: a place
or outing, a day, an event or moment (dinner, sunset, the drive), and clear categories when they help (people,
food, scenery, details). Short names, numbered in story order when there is a story ("1 Arrival - Old town"). Weak clips
(quality 1) go in "Set aside". Every clip in exactly one group. Answer in exactly this format and nothing else:
SUMMARY: two sentences on how you grouped it
GROUP: name | one short line on why these belong together
#1 #2 #5-#9
GROUP: ...
"""


def parse_groups(ans, n_items):
    summary, groups, cur = '', [], None
    for line in ans.splitlines():
        s = line.strip()
        if s.upper().startswith('SUMMARY:'):
            summary = s[8:].strip()
        elif s.upper().startswith('GROUP:'):
            name, _, why = s[6:].partition('|')
            cur = {'name': re.sub(r'[<>:"/\\|?*]', '-', name.strip()).strip(' -') or 'Group', 'why': why.strip(), 'nums': []}
            groups.append(cur)
        elif cur is not None:
            for a, b in re.findall(r'#?(\d+)(?:\s*-\s*#?(\d+))?', s):
                lo, hi = int(a), int(b or a)
                cur['nums'] += list(range(lo, min(hi, n_items) + 1)) if hi >= lo else []
    seen, problems = {}, []
    for g in groups:
        for n in g['nums']:
            if n in seen:
                problems.append(f'#{n} is in "{seen[n]}" and "{g["name"]}"')
            seen[n] = g['name']
    missing = [n for n in range(1, n_items + 1) if n not in seen]
    if missing:
        problems.append('missing: ' + ' '.join(f'#{n}' for n in missing[:60]))
    return summary, groups, problems


def group_clips():
    items = folder_items()
    lines = []
    for i, c in enumerate(items, 1):
        n = STATE['notes'].get(c['p'], {})
        lines.append(f"#{i} {(c.get('r') or '?')[5:16].replace('T', ' ')} {'photo' if c.get('kind') == 'photo' else f'{c[chr(100)]:.0f}s'} "
                     f"q{n.get('quality', '?')} | {n.get('what', c['f'])} | {n.get('place', '')} | {n.get('shot', '')}")
    prompt = f'{len(items)} clips:\n' + '\n'.join(lines)
    ans = run_inline(prompt, [], GROUP_SYSTEM, 'Group', MODELS['group'])
    summary, groups, problems = parse_groups(ans, len(items))
    if problems:
        say('Fixing the groups: ' + '; '.join(problems)[:200])
        ans = run_inline(prompt + '\n\nYour last answer had problems: ' + '; '.join(problems) + '\nAnswer again, complete, same format.\n\n' + ans,
                         [], GROUP_SYSTEM, 'Group (fix)', MODELS['group_fix'])   # Haiku missed clips: Sonnet fixes it
        summary, groups, problems = parse_groups(ans, len(items))
    if not groups:
        raise RuntimeError('Claude did not make groups. Try again.')
    plan = {'summary': summary, 'folders': []}
    placed = set()
    for g in groups:
        files = [items[n - 1]['p'] for n in g['nums'] if items[n - 1]['p'] not in placed]
        placed.update(files)
        if files:
            plan['folders'].append({'name': g['name'], 'why': g['why'], 'files': files})
    rest = [c['p'] for c in items if c['p'] not in placed]
    if rest:
        plan['folders'].append({'name': 'Other', 'why': 'Not placed by Claude.', 'files': rest})
    STATE['plan'] = plan
    apply_groups_now()
    return plan


def group_of():
    out = {}
    for f in (STATE.get('plan') or {}).get('folders', []):
        for p_ in f['files']:
            out[p_] = f['name']
    return out


def apply_groups(key, items):
    """The groups show in the library as the clips' folders (only inside the app; the files don't move)."""
    if not STATE.get('folder') or key != STATE['folder'].get('key'):
        return items
    g = group_of()
    for c in items:
        if c['p'] in g:
            c['l'] = g[c['p']]
            c['g'] = g[c['p']]
    return items


def write_notes():
    """Claude's notes, for the library's search: kept in the app (cache\\notes\\<key>.csv), not in the footage folder."""
    key = STATE['folder']['key']
    d = os.path.join(S.CACHE, 'notes'); os.makedirs(d, exist_ok=True)
    g = group_of()
    with open(os.path.join(d, f'{key}.csv'), 'w', newline='', encoding='utf-8-sig') as fh:
        w = csv.writer(fh)
        w.writerow(['File', 'Group', 'What happens', 'Good for', 'Place', 'Shot', 'Quality'])
        for c in folder_items():
            n = STATE['notes'].get(c['p'], {})
            good = ' '.join(('*' if str(n.get('quality')) in ('4', '5') else '') + t for t in (n.get('tags') or []))
            w.writerow([c['f'], g.get(c['p'], ''), n.get('what', ''), good, n.get('place', ''), n.get('shot', ''), n.get('quality', '')])


def apply_groups_now():
    write_notes()
    key = STATE['folder']['key']
    S.install_items(key, S.scan_collection(key))       # re-read notes, then apply the groups
    STATE['sorted'] = {'groups': len((STATE.get('plan') or {}).get('folders', [])), 'at': time.strftime('%Y-%m-%d %H:%M')}
    save_state()


def job_folder(path, name):
    path = os.path.normpath(os.path.expanduser(str(path).strip().strip('"')))
    if not os.path.isdir(path):
        raise ValueError(f'Folder not found: {path}')
    t0 = time.time()
    say(f'Reading the folder: {path}')
    key = S.add_collection(path, name or os.path.basename(path), background=False)
    C = S.COLLS[key]
    S.SCAN.update(state='running', key=key, name=C['name'], done=0, total=0, msg='')
    items = S.scan_collection(key, lambda a, b: S.SCAN.update(done=a, total=b))
    S.install_items(key, items)
    S.SCAN.update(state='done', msg=f'{len(items)} clips and photos')
    prev = STATE.get('folder') or {}
    if prev.get('key') != key:
        STATE.update(notes={}, plan=None, sorted=None, probe={}, dups={})
    STATE['folder'] = {'path': path, 'key': key, 'name': C['name']}
    save_state()
    items = folder_items()
    say(f'{len(items)} videos and photos. Looking at them here first: frames, sharpness, light, motion, near-identical takes.')
    prepass(items)
    say(f'Done in {time.time() - t0:.0f}s. Claude is now describing them.')
    describe_all()
    say('Claude is grouping them.')
    plan = group_clips()
    say(f"{len(plan['folders'])} groups in {time.time() - t0:.0f}s. Your files stay exactly where they are; the groups are in the library.")


def job_regroup():
    say('Claude is grouping the clips again.')
    group_clips()
    say('New groups ready.')


# ------------------------------------------------------------------------------------------------ step 2: inspiration reels
def gather_videos(paths):
    """Reels (videos) and songs (audio files) in these files and folders."""
    out = []
    for p in paths:
        p = os.path.normpath(str(p).strip().strip('"'))
        if os.path.isdir(p):
            out += [os.path.join(p, f) for f in sorted(os.listdir(p)) if f.lower().endswith(VIDEO + SONG)]
        elif os.path.isfile(p) and p.lower().endswith(VIDEO + SONG):
            out.append(p)
    return out


def add_inspirations(paths, song=None):
    vids = gather_videos(paths)
    song = song or {}
    have = {os.path.normcase(i['path']) for i in STATE['insp']}
    added = []
    for v in vids:
        if os.path.normcase(v) in have:
            continue
        base = re.sub(r'[^A-Za-z0-9]+', '-', os.path.splitext(os.path.basename(v))[0]).strip('-')[:20] or 'reel'
        key = 'insp-' + base.lower()
        while key in S.TEMPLATES or any(i['key'] == key for i in STATE['insp']):
            key += '-2'
        item = {'path': v, 'key': key, 'title': os.path.splitext(os.path.basename(v))[0][:50], 'state': 'new', 'msg': '',
                'kind': 'song' if v.lower().endswith(SONG) else 'reel'}
        if item['kind'] == 'song':
            item['key'] = key.replace('insp-', 'song-', 1)
            item['song'] = {'length': max(5.0, min(90.0, float(song.get('length') or 15))),
                            'pace': song.get('pace') if song.get('pace') in ('auto', '1', '2', '4') else 'auto'}
        STATE['insp'].append(item)
        added.append(v)
    save_state()
    return added


TEMPLATE_SYSTEM = """You turn an Instagram reel the person loves into a template, so their own clips can recreate it
exactly: same song, same cuts, same words. The cuts and the sound are already taken from the video. Your job:
1. Read every word that appears on screen, exactly as written (keep the language, line breaks and emoji), with when
   it appears and disappears and where it sits. Use frames to check timing and position.
2. Describe what every shot shows (subject, kind of shot, motion), so clips can be matched to it later.
3. Give the template a short title.
Then call save_template once."""


def make_song_template(ins):
    """A song: the app finds the beat and the best part and cuts on the beat. No Claude needed, instant."""
    v, key, o = ins['path'], ins['key'], ins.get('song') or {}
    for ext in ('.json', '.m4a', '.mp4'):
        p_ = os.path.join(S.HERE, 'templates', key + ext)
        if os.path.exists(p_):
            os.remove(p_)
    say(f"Song {os.path.basename(v)}: finding the beat and the best {o.get('length', 15):g} seconds")
    cmd = [sys.executable, os.path.join(S.HERE, 'tools', 'song_template.py'), v, '--key', key, '--title', ins['title'],
           '--length', str(o.get('length', 15)), '--pace', str(o.get('pace', 'auto'))]
    if o.get('start') is not None:
        cmd += ['--start', str(o['start'])]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace', cwd=S.HERE,
                       env={**os.environ, 'PYTHONIOENCODING': 'utf-8', 'PYTHONUTF8': '1'})
    if r.returncode != 0:
        last = [l for l in (r.stderr or r.stdout).strip().splitlines() if l.strip()]
        raise RuntimeError(last[-1][:200] if last else 'could not read the song')
    S.load_templates()
    T = json.load(open(os.path.join(S.HERE, 'templates', key + '.json'), encoding='utf-8'))
    si = T.get('song_info') or {}
    ins.update(state='ready', msg=f"{si.get('bpm', 0):.0f} BPM · from {si.get('start', 0):.0f}s · {len(T['cuts']) + 1} shots")
    save_state()
    say(f"{ins['title']}: {ins['msg']}")


def make_template(ins):
    if ins.get('kind') == 'song':
        return make_song_template(ins)
    v, key = ins['path'], ins['key']
    say(f"Template from {os.path.basename(v)}: finding the cuts and taking the sound")
    r = subprocess.run([sys.executable, os.path.join(S.HERE, 'tools', 'make_template.py'), v, '--key', key, '--title', ins['title']],
                       capture_output=True, text=True, encoding='utf-8', errors='replace', cwd=S.HERE,
                       env={**os.environ, 'PYTHONIOENCODING': 'utf-8', 'PYTHONUTF8': '1'})   # titles with emoji (💗 ✨) broke Windows' console
    if r.returncode != 0 and 'already exists' not in (r.stderr + r.stdout):
        last = [l for l in (r.stderr or r.stdout).strip().splitlines() if l.strip()]
        raise RuntimeError(last[-1][:200] if last else 'could not read the video')
    tp = os.path.join(S.HERE, 'templates', key + '.json')
    T = json.load(open(tp, encoding='utf-8'))
    b = [0] + T['cuts'] + [T['total']]
    sheetp = os.path.join(S.HERE, 'cache', 'template_frames', key, 'shots.jpg')
    say(f"{len(b) - 1} shots, {T['total'] / S.FPS:.1f}s. Claude is reading the words and the shots.")

    def t_sheet(a):
        im = Image.open(sheetp).convert('RGB')
        if im.width > 1800:
            im.thumbnail((1800, 4000))
        return [img(im), {'type': 'text', 'text': 'Middle frame of every shot, labelled with its frames (30 fps).'}]

    def t_frames(a):
        ts = [float(x) for x in (a.get('seconds') or [])][:12]
        tiles = []
        for t in ts:
            rr = subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{max(0, t):.3f}', '-i', v, '-frames:v', '1', '-vf', 'scale=360:-2',
                                 '-f', 'image2pipe', '-vcodec', 'png', '-'], capture_output=True)
            try:
                tiles.append((t, Image.open(io.BytesIO(rr.stdout)).convert('RGB')))
            except Exception:
                pass
        if not tiles:
            return txt('No frames.')
        w, h = tiles[0][1].size
        Sx = Image.new('RGB', (len(tiles) * (w + 6), h + 26), 'white'); d = ImageDraw.Draw(Sx)
        for i, (t, im) in enumerate(tiles):
            Sx.paste(im, (i * (w + 6), 24)); d.text((i * (w + 6) + 4, 4), f'{t:.2f}s', fill='black', font=S.fontfind.load('segoeuib.ttf', 16))
        return [img(Sx)]

    def t_save(a):
        texts = []
        for L in a.get('texts') or []:
            f0, f1 = int(round(float(L.get('from', 0)) * S.FPS)), int(round(float(L.get('to', 0)) * S.FPS))
            texts.append({'text': str(L.get('text', '')), 'f0': max(0, f0), 'f1': max(f0 + 1, min(T['total'], f1)), 'x': float(L.get('x', 0.5)),
                          'y': float(L.get('y', 0.5)), 'size': int(L.get('size', 64)), 'style': L.get('style') if L.get('style') in S.STYLES else 'clean',
                          'anim_in': L.get('animation') if L.get('animation') in ('none', 'fade', 'type', 'words') else 'none', 'anim_out': 'none',
                          'lh': 1.15, **({'color': L['color']} if re.fullmatch(r'#[0-9a-fA-F]{6}', str(L.get('color', ''))) else {})})
        T['texts'] = texts
        T['shots'] = [str(x) for x in (a.get('shots') or [])][:len(b) - 1]
        if a.get('title'):
            T['title'] = str(a['title'])[:60]
        json.dump(T, open(tp, 'w', encoding='utf-8'), indent=1, ensure_ascii=False)
        return txt(f"Saved: {len(texts)} words/lines, {len(T['shots'])} shot descriptions.")

    tools = {
        'shot_sheet': ('The middle frame of every shot.', {'type': 'object', 'properties': {}}, t_sheet),
        'frames_at': ('Frames of the original at these times (seconds), to read words and timing.',
                      {'type': 'object', 'properties': {'seconds': {'type': 'array', 'items': {'type': 'number'}}}}, t_frames),
        'save_template': ('Save the words, shot descriptions and title.', {'type': 'object', 'required': ['texts', 'shots'], 'properties': {
            'title': {'type': 'string'},
            'shots': {'type': 'array', 'items': {'type': 'string'}, 'description': 'one line per shot, in order: what it shows'},
            'texts': {'type': 'array', 'items': {'type': 'object', 'required': ['text', 'from', 'to'], 'properties': {
                'text': {'type': 'string'}, 'from': {'type': 'number'}, 'to': {'type': 'number'},
                'x': {'type': 'number', 'description': 'centre, 0-1 of width'}, 'y': {'type': 'number', 'description': 'centre, 0-1 of height'},
                'size': {'type': 'integer', 'description': 'pixels on a 1080x1920 reel (40-140)'},
                'style': {'type': 'string', 'enum': list(S.STYLES)}, 'color': {'type': 'string'},
                'animation': {'type': 'string', 'enum': ['none', 'fade', 'type', 'words']}}}}}}, t_save),
    }
    shots = '\n'.join(f'shot {i + 1}: {b[i] / S.FPS:.2f}-{b[i + 1] / S.FPS:.2f}s' for i in range(len(b) - 1))
    run_claude(f'The reel is {T["total"] / S.FPS:.2f}s long, cut into these shots:\n{shots}\n\nLook at shot_sheet, check words with '
               f'frames_at where needed, then save_template.', TEMPLATE_SYSTEM, tools, label=f'Template {key}', model=MODELS['template'], effort=EFFORT['template'])
    S.load_templates()
    ins.update(state='ready', title=json.load(open(tp, encoding='utf-8')).get('title', ins['title']), msg=f'{len(b) - 1} shots')
    save_state()


def job_templates():
    for ins in STATE['insp']:
        if JOB['state'] != 'running':
            return
        if ins['state'] != 'ready':
            try:
                make_template(ins)
            except Exception as e:
                ins.update(state='error', msg=str(e)[:200]); save_state()
                say(f"Could not use {os.path.basename(ins['path'])}: {e}", 'Error')
    say('Inspiration reels are ready.')


# ------------------------------------------------------------------------------------------------ step 3: build reels
BUILD_SYSTEM = """You are a reel editor. You recreate an inspiration reel with the person's own footage: the template
keeps the song, every cut and the words; you choose which clip fills each shot, and which moment of it.
- Match what each original shot does (subject, kind of shot, motion, energy) using the clip notes, and look at clips
  before you commit when unsure.
- Portrait clips fit a 9:16 reel best. A clip must be at least as long as its shot (check the seconds).
- Open with the strongest hook. Build a little story across the reel. Avoid using a clip twice unless needed.
- Calm, simple shots under words so they stay readable. Best shots (quality 4-5) on the big beats.
- Choose "start" (seconds into the clip) so the best moment plays in the shot.
- When the template is a song (shots say "music: ... energy"), match the music: calm, wide or slow shots on low
  energy, motion and people on high energy, your very best shot where the beat drops.
Call build_reel once with one pick per shot, in order. Then say in two sentences what you made."""


def build_reel(tkey, brief, folders):
    T = S.TEMPLATES[tkey]
    b = [0] + T['cuts'] + [T['total']]
    key = STATE['folder']['key']
    g = group_of()
    pool = [c for c in S.COLL_ITEMS if c.get('col') == key and (not folders or (g.get(c['p']) or os.path.dirname(c['p']) or '(top)') in folders
                                                                   or (not g.get(c['p']) and '' in folders and not os.path.dirname(c['p'])))]
    if not pool:
        raise ValueError('No clips to use. Pick at least one folder.')
    by = {c['id']: c for c in pool}
    made = {}

    def t_template(a):
        lines = [f"\"{T['title']}\": {T['total'] / S.FPS:.2f}s, {len(b) - 1} shots."]
        sd = T.get('shots') or []
        for i in range(len(b) - 1):
            words = ' / '.join(L['text'].replace('\n', ' ') for L in T.get('texts', []) if L['f0'] < b[i + 1] and L['f1'] > b[i])
            lines.append(f"shot {i + 1}: {(b[i + 1] - b[i]) / S.FPS:.2f}s long" + (f" | original shows: {sd[i]}" if i < len(sd) else '') +
                         (f' | words: {words}' if words else ''))
        return txt('\n'.join(lines))

    def t_clips(a):
        q = (a.get('search') or '').lower().split()
        rows = []
        for c in pool:
            n = STATE['notes'].get(c['p'], {})
            hay = ' '.join(str(v) for v in n.values()).lower() + ' ' + c['p'].lower()
            if all(w in hay for w in q):
                rows.append(f"{c['id']}: {'photo' if c.get('kind') == 'photo' else f'{c[chr(100)]:.1f}s'} {c.get('o')} | {g.get(c['p']) or os.path.dirname(c['p'])} | "
                            f"{n.get('what', c['f'])} | {n.get('shot', '')} | q{n.get('quality', '?')}")
        return txt(f'{len(rows)} clips (id: length shape | folder | what | shot | quality):\n' + '\n'.join(rows[:400]))

    def t_look(a):
        cid = int(a.get('clip', -1))
        c = by.get(cid)
        if not c:
            return txt('Not one of the clips you can use.')
        ts = [float(x) for x in (a.get('seconds') or [c.get('d', 0) / 2])][:6]
        tiles = []
        for t in ts:
            if c.get('kind') == 'photo':
                im = S.open_photo(cid); im.thumbnail((360, 360)); tiles.append((0, im)); break
            rr = subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{max(0, min(t, c["d"] - 0.05)):.2f}', '-i', S.src_path(cid), '-frames:v', '1',
                                 '-vf', 'scale=-2:360', '-f', 'image2pipe', '-vcodec', 'png', '-'], capture_output=True)
            try:
                tiles.append((t, Image.open(io.BytesIO(rr.stdout)).convert('RGB')))
            except Exception:
                pass
        if not tiles:
            return txt('Could not read that clip.')
        Sx = Image.new('RGB', (sum(im.width + 6 for _, im in tiles), 386), 'white'); d = ImageDraw.Draw(Sx); x = 0
        for t, im in tiles:
            Sx.paste(im, (x, 24)); d.text((x + 4, 4), f'{t:.1f}s', fill='black', font=S.fontfind.load('segoeuib.ttf', 16)); x += im.width + 6
        return [img(Sx)]

    def t_orig(a):
        i = int(a.get('shot', 1)) - 1
        if not 0 <= i < len(b) - 1:
            return txt(f'Shots are 1-{len(b) - 1}.')
        mid = (b[i] + b[i + 1]) / 2 / S.FPS
        rr = subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{mid:.2f}', '-i', os.path.join(S.INSP, tkey + '.mp4'), '-frames:v', '1',
                             '-vf', 'scale=-2:480', '-f', 'image2pipe', '-vcodec', 'png', '-'], capture_output=True)
        try:
            return [img(Image.open(io.BytesIO(rr.stdout)).convert('RGB'))]
        except Exception:
            return txt('Could not read the original.')

    def t_build(a):
        picks = a.get('picks') or []
        if len(picks) != len(b) - 1:
            return txt(f'Need exactly {len(b) - 1} picks (one per shot); got {len(picks)}.')
        slots = []
        for i, pk in enumerate(picks):
            c = by.get(int(pk.get('clip', -1)))
            if not c:
                return txt(f'Shot {i + 1}: clip {pk.get("clip")} is not one you can use.')
            need = (b[i + 1] - b[i]) / S.FPS
            start = 0.0 if c.get('kind') == 'photo' else round(max(0.0, min(float(pk.get('start', c['d'] / 2 - need / 2)), c['d'] - need)), 2)
            sl = {'clip': c['id'], 'in': start, 'cx': float(pk.get('x', 0.5)), 'cy': float(pk.get('y', 0.5)), 'zoom': max(1.0, float(pk.get('zoom', 1))),
                  'reverse': False}
            if c.get('kind') == 'photo':
                sl['move'] = 'in'
            slots.append(sl)
        p = json.loads(json.dumps(S.starter(tkey)))
        p.update(id='', name=(a.get('name') or T['title'])[:60], slots=slots)
        p = S.validate_project(p)
        p['id'] = 'p' + uuid.uuid4().hex[:10]
        p['updated'] = int(time.time() * 1000)
        json.dump(p, open(S.project_path(p['id']), 'w', encoding='utf-8'), indent=1, ensure_ascii=False)
        S.log_save(p, 'claude')
        made['p'] = p
        return txt(f'Reel "{p["name"]}" made with {len(slots)} shots.')

    tools = {
        'template': ('The inspiration: every shot, its length, what the original shows, and the words.', {'type': 'object', 'properties': {}}, t_template),
        'clips': ('The clips you can use, with notes. search narrows it (words that must all appear).',
                  {'type': 'object', 'properties': {'search': {'type': 'string'}}}, t_clips),
        'look_at_clip': ('Frames of a clip at some seconds.', {'type': 'object', 'required': ['clip'], 'properties': {
            'clip': {'type': 'integer'}, 'seconds': {'type': 'array', 'items': {'type': 'number'}}}}, t_look),
        'original_shot': ('A frame of the original reel\'s shot.', {'type': 'object', 'required': ['shot'], 'properties': {'shot': {'type': 'integer'}}}, t_orig),
        'build_reel': ('Make the reel: one pick per shot, in order.', {'type': 'object', 'required': ['picks'], 'properties': {
            'name': {'type': 'string'},
            'picks': {'type': 'array', 'items': {'type': 'object', 'required': ['clip'], 'properties': {
                'clip': {'type': 'integer'}, 'start': {'type': 'number', 'description': 'seconds into the clip'},
                'x': {'type': 'number', 'description': 'aim left-right 0-1'}, 'y': {'type': 'number'},
                'zoom': {'type': 'number', 'description': '1-2'}}}}}}, t_build),
    }
    prompt = (f'Make a reel on the template "{T["title"]}" from the person\'s footage.' + (f'\nTheir wishes: {brief}' if brief else '') +
              '\nStart with template and clips, look where needed, then build_reel.')
    words = run_claude(prompt, BUILD_SYSTEM, tools, label=f'Build {tkey}', model=MODELS['build'], effort=EFFORT['build'])
    if 'p' not in made:
        raise RuntimeError('Claude did not finish the reel. Try again.')
    p = made['p']
    STATE['reels'].insert(0, {'id': p['id'], 'name': p['name'], 'template': tkey, 'note': words[:600], 'at': time.strftime('%Y-%m-%d %H:%M')})
    save_state()
    say(f'Made "{p["name"]}". {words[:600]}', 'Claude')
    return p['id']


def job_build(keys, brief, folders):
    for k in keys:
        if JOB['state'] != 'running':
            return
        say(f"Claude is building a reel on \"{S.TEMPLATES[k]['title']}\"")
        build_reel(k, brief, folders)


# ------------------------------------------------------------------------------------------------ state for the page
def public_state():
    f = STATE.get('folder')
    items = folder_items() if f else []
    tree = {}
    g = group_of()
    for c in items:
        d = g.get(c['p']) or os.path.dirname(c['p']) or '(top)'
        tree[d] = tree.get(d, 0) + 1
    thumbs = {}
    for c in items:
        thumbs[c['p']] = f"/pthumb/{c['id']}.jpg" if c.get('kind') == 'photo' else f"/thumbs/{c['id']:04d}_{min(1, c.get('n', 4) - 1):02d}.jpg"
    plan = STATE.get('plan')
    if plan:
        plan = {**plan, 'folders': [{**fo, 'thumbs': [thumbs.get(p) for p in fo['files'][:6] if thumbs.get(p)]} for fo in plan['folders']]}
    return {'folder': f, 'count': len(items), 'described': sum(1 for c in items if c['p'] in STATE['notes']), 'plan': plan,
            'sorted': STATE.get('sorted'), 'tree': tree, 'canUndo': False, 'dups': len(STATE.get('dups') or {}),
            'insp': STATE['insp'], 'templates': [{'key': k, 'title': T['title'], 'shots': len(T['cuts']) + 1, 'secs': round(T['total'] / S.FPS, 1),
                                                  'song': T.get('song', True)} for k, T in S.TEMPLATES.items()],
            'reels': [r for r in STATE['reels'] if os.path.exists(S.project_path(r['id']))],
            'job': {k: JOB[k] for k in ('id', 'kind', 'state', 'msg', 'started')} | {'log': JOB['log'][-80:]},
            'claude': claude_status()}


_CS = {'t': 0, 'v': None}


def claude_status():
    if not _CS['v'] or time.time() - _CS['t'] > (60 if _CS['v'].get('loggedIn') else 5):
        _CS.update(t=time.time(), v=S.chat_status())
    return _CS['v']


def pick(kind):
    """A native folder / file picker on this computer (the browser can't give real paths).
    Mac: Finder's own dialog (AppleScript). Windows/Linux: tkinter. If neither works, the page asks for a pasted path."""
    if sys.platform == 'darwin':
        if kind == 'folder':
            scr = 'POSIX path of (choose folder with prompt "Choose a folder")'
        else:
            scr = ('set fs to choose file with prompt "Choose reels or songs" of type {"public.movie", "public.audio", "mp4", "mov", "m4v", "mp3", "m4a", "wav", "aac", "flac"} with multiple selections allowed\n'
                   'set out to ""\nrepeat with f in fs\nset out to out & POSIX path of f & linefeed\nend repeat\nreturn out')
        r = subprocess.run(['osascript', '-e', 'tell application "System Events" to activate', '-e', scr],
                           capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=600)
        return [os.path.normpath(x.strip()) for x in r.stdout.splitlines() if x.strip()]        # cancelled: empty
    code = ('import tkinter as t, tkinter.filedialog as f, json, sys\nr=t.Tk(); r.withdraw(); r.attributes("-topmost", True)\n' +
            ('p=f.askdirectory(title="Choose a folder")\nprint(json.dumps([p] if p else []))' if kind == 'folder' else
             'p=f.askopenfilenames(title="Choose reels", filetypes=[("Reels and songs","*.mp4 *.mov *.m4v *.mp3 *.m4a *.wav *.aac *.flac *.ogg"),("Videos","*.mp4 *.mov *.m4v"),("Songs","*.mp3 *.m4a *.wav *.aac *.flac *.ogg")])\nprint(json.dumps(list(p)))'))
    try:
        r = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=600)
        return [os.path.normpath(x) for x in json.loads(r.stdout.strip() or '[]')]
    except Exception:
        return []


def save_upload(name, data):
    d = os.path.join(S.HERE, 'uploads')
    os.makedirs(d, exist_ok=True)
    name = re.sub(r'[<>:"/\\|?*]', '', os.path.basename(name)) or 'reel.mp4'
    fp = os.path.join(d, name)
    stem, ext = os.path.splitext(fp)
    i = 2
    while os.path.exists(fp):
        fp = f'{stem} ({i}){ext}'; i += 1
    open(fp, 'wb').write(data)
    return fp


def handle(path, data, query):
    """POST /api/flow/... from the page. Returns a JSON-able dict."""
    if path == '/api/flow/state':
        return public_state()
    if path == '/api/flow/usage':
        return {'usage': USAGE}
    if path == '/api/flow/pick':
        return {'paths': pick(data.get('kind', 'folder'))}
    if path == '/api/flow/folder':
        start_job('folder', job_folder, data['path'], data.get('name'))
        return {'ok': True}
    if path == '/api/flow/redo-plan':
        start_job('plan', job_regroup)
        return {'ok': True}
    if path == '/api/flow/plan':                 # the user renamed groups
        old = STATE.get('plan') or {}
        for f, n in zip(old.get('folders', []), (data.get('plan') or {}).get('folders', [])):
            nm = re.sub(r'[<>:"/\|?*]', '-', str(n.get('name') or '')).strip()
            if nm:
                f['name'] = nm[:60]
        STATE['plan'] = old
        apply_groups_now()
        return {'ok': True}
    if path == '/api/flow/insp/add':
        added = add_inspirations(data.get('paths') or [], data.get('song'))
        if not added:
            return {'ok': False, 'msg': 'No new reels or songs found there (videos: .mp4 .mov .m4v; songs: .mp3 .m4a .wav .aac .flac).'}
        start_job('templates', job_templates)
        return {'ok': True, 'added': len(added)}
    if path == '/api/flow/insp/remove':
        STATE['insp'] = [i for i in STATE['insp'] if i['key'] != data.get('key')]; save_state()
        return {'ok': True}
    if path == '/api/flow/insp/song':             # change a song's length, pace or start, then cut it again
        it = next((i for i in STATE['insp'] if i['key'] == data.get('key') and i.get('kind') == 'song'), None)
        if not it:
            raise ValueError('No such song.')
        o = it.setdefault('song', {})
        if data.get('length'):
            o['length'] = max(5.0, min(90.0, float(data['length'])))
        if data.get('pace') in ('auto', '1', '2', '4'):
            o['pace'] = data['pace']
        if 'start' in data:
            o['start'] = None if data['start'] in (None, '') else max(0.0, float(data['start']))
        it['state'] = 'new'
        save_state()
        start_job('templates', job_templates)
        return {'ok': True}
    if path == '/api/flow/insp/retry':
        start_job('templates', job_templates)
        return {'ok': True}
    if path == '/api/flow/build':
        keys = [k for k in data.get('templates') or [] if k in S.TEMPLATES]
        if not keys:
            raise ValueError('Pick at least one inspiration (or Blank).')
        start_job('build', job_build, keys, str(data.get('brief') or '')[:1000], data.get('folders') or [])
        return {'ok': True}
    if path == '/api/flow/stop':
        stop_job()
        return {'ok': True}
    if path == '/api/flow/reset':
        STATE.update(folder=None, notes={}, plan=None, sorted=None, probe={}, dups={}); save_state()
        return {'ok': True}
    raise ValueError('Unknown flow request')
