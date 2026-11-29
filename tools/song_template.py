"""Turn a song into a Reel Studio template: cuts on the beat, over the song's best-sounding part. No Claude needed.

    python tools/song_template.py "<song.mp3>" --key song-x --title "My song" [--length 15] [--pace auto|1|2|4] [--start 42.5]

- finds the tempo and every beat (spectral flux onsets + autocorrelation, numpy only)
- picks the section: --start, or the loudest stretch of --length seconds (usually the chorus), starting on a beat
- cuts every N beats: --pace 1/2/4 beats, or auto (shots of about 0.8 s, longer when the music is calm)
- writes templates/<key>.json, .m4a (the section, faded out) and .mp4 (a waveform video for the "Original" panel)
- each shot gets a note about the music there ("high energy", "beat drop"), so Claude can match clips to it
"""
import argparse, json, os, re, subprocess, sys
import numpy as np

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FPS, SR, HOP = 30, 22050, 512


def load(path):
    r = subprocess.run(['ffmpeg', '-v', 'error', '-i', path, '-ac', '1', '-ar', str(SR), '-f', 'f32le', '-'], capture_output=True)
    a = np.frombuffer(r.stdout, np.float32)
    if len(a) < SR:
        sys.exit('Could not read that song (or it is shorter than a second).')
    return a


def onset_envelope(a):
    n = 2048
    win = np.hanning(n).astype(np.float32)
    frames = np.lib.stride_tricks.sliding_window_view(a, n)[::HOP] * win
    mag = np.log1p(np.abs(np.fft.rfft(frames, axis=1)))
    flux = np.maximum(0, np.diff(mag, axis=0)).sum(axis=1)
    flux = np.concatenate([[0], flux])
    flux -= np.convolve(flux, np.ones(16) / 16, mode='same')                 # remove the slow trend
    return np.maximum(0, flux), np.sqrt((frames ** 2).mean(axis=1))


def tempo(env):
    fps = SR / HOP
    ac = np.correlate(env, env, mode='full')[len(env) - 1:]
    lags = np.arange(len(ac))
    bpm = 60 * fps / np.maximum(lags, 1)
    ok = (bpm >= 70) & (bpm <= 180)
    w = ac * np.exp(-0.5 * (np.log2(np.maximum(bpm, 1) / 120) / 0.9) ** 2)  # prefer tempos near 120
    lag = int(lags[ok][np.argmax(w[ok])])
    if 1 <= lag < len(ac) - 1:                               # between frames: a parabola through the peak
        y0, y1, y2 = ac[lag - 1], ac[lag], ac[lag + 1]
        den = y0 - 2 * y1 + y2
        lag = lag + (0.5 * (y0 - y2) / den if den else 0.0)
    return 60 * fps / lag, float(lag)


def beats(env, lag):
    """Beats one `lag` apart (fractional), starting at the phase that lines up best with the onsets; each beat is
    nudged to its nearby peak and the next one is predicted from there, so the grid never drifts off the music."""
    step = max(1, int(round(lag)))
    best = max(range(step), key=lambda ph: sum(env[int(round(ph + k * lag))] for k in range(int((len(env) - ph) / lag))))
    out, t = [], float(best)
    while t < len(env):
        i = int(round(t))
        lo, hi = max(0, i - 3), min(len(env), i + 4)
        pk = lo + int(np.argmax(env[lo:hi])) if hi > lo else i
        b = pk if env[pk] > 0.3 * env[lo:hi].max(initial=0) + 1e-9 and abs(pk - t) <= 3 else t
        out.append(b)
        t = 0.7 * (b + lag) + 0.3 * (t + lag)               # follow the music, gently
    return np.array(sorted(set(round(x, 2) for x in out))) * HOP / SR


def refine(a, bt, lo, hi):
    """Put each beat between lo and hi seconds exactly on its hit. beats() labels a beat by the START of its 93 ms
    analysis window, which put cuts 1-3 frames early. Here a finer onset curve (6 ms steps, 46 ms window, labelled
    by the window's centre) is searched within 70 ms of each beat's own window centre, and the strongest hit wins."""
    n, hop = 1024, 128
    s0 = max(0, int(lo * SR))
    seg = a[s0:int(hi * SR)]
    if len(seg) < 4 * n:
        return bt
    frames = np.lib.stride_tricks.sliding_window_view(seg, n)[::hop] * np.hanning(n).astype(np.float32)
    fq = np.fft.rfftfreq(n, 1 / SR)
    mag = np.log1p(10 * np.abs(np.fft.rfft(frames, axis=1)[:, (fq >= 40) & (fq <= 4000)]))   # kick + snare, not hi-hats
    flux = np.concatenate([[0], np.maximum(0, np.diff(mag, axis=0)).sum(axis=1)])
    tf = (s0 + np.arange(len(flux)) * hop + n / 2) / SR
    out, inside = [], []
    for b in bt:
        c = b + 2048 / 2 / SR                               # the coarse beat's own window centre
        if lo + 0.1 <= c <= hi - 0.1:
            m = (tf >= c - 0.07) & (tf <= c + 0.07)
            if m.any():
                b = float(tf[m][np.argmax(flux[m])])
                inside.append(len(out))
        out.append(b)
    out = np.array(out, dtype=float)
    # keep the pulse steady: a beat more than 30 ms off the line through its neighbours (an early pickup note,
    # a fill) goes back onto that line. Live music that drifts slowly still follows, beat by beat.
    fixed = out.copy()
    for i in inside:
        nb = [j for j in inside if abs(j - i) <= 4]
        if len(nb) < 5:
            continue
        x, y = np.array(nb, float), out[nb]
        for _ in range(2):
            p = np.polyfit(x, y, 1)
            keep = np.abs(y - np.polyval(p, x)) <= 0.04
            if keep.sum() >= 4:
                x, y = x[keep], y[keep]
        p = np.polyfit(x, y, 1)
        if abs(out[i] - np.polyval(p, i)) > 0.03:
            fixed[i] = float(np.polyval(p, i))
    return np.array(sorted(set(round(x, 3) for x in fixed)))


def main():
    p = argparse.ArgumentParser()
    p.add_argument('song'); p.add_argument('--key', required=True); p.add_argument('--title', required=True)
    p.add_argument('--length', type=float, default=15); p.add_argument('--pace', default='auto'); p.add_argument('--start', type=float)
    o = p.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,40}', o.key):
        sys.exit('--key: letters, digits, - or _')
    a = load(o.song)
    dur = len(a) / SR
    env, rms = onset_envelope(a)
    bpm, lag = tempo(env)
    bt = beats(env, lag)
    L = max(5.0, min(o.length, dur))
    if o.start is not None:
        start = max(0.0, min(o.start, dur - L))
    else:                                                    # the loudest stretch, skipping the very start and end
        fps = SR / HOP
        win = max(1, int(L * fps))
        cs = np.concatenate([[0], np.cumsum(rms)])
        means = (cs[win:] - cs[:-win]) / win
        lo = int(min(dur * 0.08, 8) * fps)
        hi = len(means) - int(2 * fps) if dur > L + 10 else len(means)
        if len(means) == 0 or hi <= lo:                      # the song is barely longer than the reel: use its start
            start = 0.0
        else:
            start = (lo + int(np.argmax(means[lo:hi]))) / fps
    bt = refine(a, bt, start - 1.0, start + L + 1.0)         # exact beat times in (and around) the section
    cand = bt[(bt >= start - 0.3) & (bt <= start + 1.5)]
    if len(cand):
        start = float(cand[0])
    start = max(0.0, min(start, dur - L))
    sec = bt[(bt > start + 0.2) & (bt < start + L - 0.3)] - start
    period = 60 / bpm
    if o.pace in ('1', '2', '4'):
        step = int(o.pace)
    else:
        step = max(1, int(round(0.8 / period)))
    total = int(round(L * FPS))
    fps_a = SR / HOP
    seg_rms = lambda t0, t1: float(rms[int((start + t0) * fps_a):max(int((start + t0) * fps_a) + 1, int((start + t1) * fps_a))].mean())
    allr = np.percentile(rms[int(start * fps_a):int((start + L) * fps_a)], [33, 66])
    cuts, last = [], 0.0
    for i, t in enumerate(sec):
        s_ = step
        if o.pace == 'auto' and seg_rms(last, t) < allr[0]:
            s_ = step * 2                                    # calm music: longer shots
        if i % s_ == 0 or (t - last) >= period * s_ * 0.98:
            if t - last >= 0.3:
                cuts.append(t); last = t
    cuts = sorted({int(round(t * FPS)) for t in cuts if 9 <= t * FPS <= total - 9})
    b = [0] + cuts + [total]
    shots, prev = [], None
    for i in range(len(b) - 1):
        e = seg_rms(b[i] / FPS, b[i + 1] / FPS)
        lvl = 'high' if e > allr[1] else 'low' if e < allr[0] else 'medium'
        note = f'music: {lvl} energy'
        if prev is not None and e > prev * 1.6 and lvl == 'high':
            note += ', the beat drops here (a strong shot)'
        if i == 0:
            note += ', the opening: a hook'
        if i == len(b) - 2:
            note += ', the ending'
        shots.append(note); prev = e
    tdir = os.path.join(APP, 'templates'); os.makedirs(tdir, exist_ok=True)
    m4a, mp4 = os.path.join(tdir, o.key + '.m4a'), os.path.join(tdir, o.key + '.mp4')
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-ss', f'{start:.3f}', '-t', f'{L:.3f}', '-i', o.song, '-vn', '-af',
                    f'afade=t=out:st={max(0, L - 0.4):.3f}:d=0.4', '-c:a', 'aac', '-b:a', '192k', m4a], check=True)
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', m4a, '-filter_complex',
                    f'[0:a]showwaves=s=540x960:mode=cline:rate={FPS}:colors=0x23d4c4,format=yuv420p[v]', '-map', '[v]', '-map', '0:a',
                    '-c:v', 'libx264', '-crf', '28', '-preset', 'veryfast', '-c:a', 'aac', '-b:a', '128k', '-shortest', '-movflags', '+faststart', mp4],
                   check=True)
    T = {'key': o.key, 'title': o.title, 'song': True, 'col': '', 'total': total, 'cuts': cuts, 'grade': 'natural', 'texts': [],
         'audio': o.key + '.m4a', 'insp': o.key + '.mp4', 'shots': shots, 'source': 'song',
         'song_info': {'bpm': round(bpm, 1), 'start': round(start, 2), 'length': round(L, 2), 'pace': o.pace}}
    json.dump(T, open(os.path.join(tdir, o.key + '.json'), 'w', encoding='utf-8'), indent=1, ensure_ascii=False)
    print(f'{o.title}: {bpm:.0f} BPM, from {start:.1f}s for {L:.0f}s, {len(cuts) + 1} shots')


if __name__ == '__main__':
    main()
