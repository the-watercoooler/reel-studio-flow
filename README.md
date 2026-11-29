# Reel Studio Flow

A separate app built from Reel Studio's code. It turns a folder of footage into a finished reel in four steps, with
Claude doing the heavy lifting. Your original Reel Studio stays untouched. This app has its own reels, templates,
settings and port, and both can run at the same time.

## Download

- **Windows 10/11:** [Reel-Studio-Flow-Windows.zip](https://github.com/the-watercoooler/reel-studio-flow/releases/latest/download/Reel-Studio-Flow-Windows.zip).
  Unzip it, double-click **Set up Reel Studio Flow.bat** once, then start **Reel Studio Flow** from the Desktop.
- **Mac:** [Reel-Studio-Flow-Mac.zip](https://github.com/the-watercoooler/reel-studio-flow/releases/latest/download/Reel-Studio-Flow-Mac.zip).
  Unzip it and double-click **Reel Studio Flow.app**. The first time, right-click it and choose **Open**.
- You also need [Claude Code](https://claude.com/claude-code), signed in with your Claude account. The app uses your
  Claude plan, not an API key.

**Start:** double-click **Start Reel Studio Flow.bat** (Mac: `.command`). It opens http://localhost:8790.

**One screen:** it's the Reel Studio editor with a **✦ Claude** column on the right, which has two tabs:
- **Steps:** footage → inspiration → create.
- **Chat:** edits in your own words.

The reel Claude makes opens right there in the middle.

## The four steps

1. **Your footage**: pick a folder (Browse… or paste the path). **Your files never move, and nothing is written into
   the folder.** The groups show in the app's library, and the notes are kept in `cache
otes`.
   - **A quick local pass, no Claude:** frames chosen by clip length. Under 3 s gets 1; 3–10 s gets 2; 10–30 s gets 3;
     30 s–1 min gets 4; 1–3 min gets 8; longer clips get 10, plus up to 6 at scene changes. The pass also measures
     sharpness, light and motion, and spots near-identical takes. Only the best take of those is shown to Claude.
   - **Describe:** Claude Haiku. Each turn gets up to 3 contact sheets of 24 frames, inside the message itself, and
     answers one short line per clip. Up to 3 turns run at once.
   - **Group:** Claude Haiku. One turn over the notes, clips named by number, so the groups come from the content. If
     the answer misses clips, Sonnet fixes it. Rename any group, or **Group again**.
   - Measured on 13 clips: **34 s instead of 83 s**, and **about 3.9k input tokens instead of 31k**.
2. **Inspiration**: give one reel or many you'd like to copy, **or just a song**.
   - A song needs no Claude. The app finds the tempo and every beat, picks the best-sounding part, and cuts on the
     beat. You choose the length (10-60 s), how often it cuts (auto, every 1, 2 or 4 beats) and, if you like, where
     it starts. Each shot is labelled with the music's energy, so Claude puts calm shots on calm parts and the best
     shot where the beat drops.
   - Use file pickers, a whole folder, pasted paths, or drag them onto the page.
   - For each one, the app takes the song and finds the cuts. Claude reads every on-screen word with its timing and
     position, and notes what each shot shows.
   - Reading a reel uses Claude Opus 5.5 at medium effort.
3. **Create**: choose which inspirations and which folders to use, and add a note if you like ("focus on the beach
   day"). Claude picks a clip and a moment for every shot and saves the reel. With no inspiration, it cuts to the
   built-in 15-second beat. Creating uses Claude Opus 5.5 at medium effort.
4. **Edit & export**: the reel opens in the middle of the same screen.
   - Swap shots, change words and colour, and use the ✦ Chat for edits.
   - 🎨 Look → 🎚 Adjust: exposure, brightness, contrast, highlights, shadows, warmth, saturation, structure,
     sharpening and more, for the whole reel or one shot.
   - Layout (in a shot's panel): 2 to 5 clips stacked in bands, 2 or 3 side by side, or a 2×2 grid, each with its
     own clip, start and framing.
   - Export for Instagram.

## How Claude runs

- Claude runs through your own **Claude Code** (`claude -p`), on your Claude plan. No API key is used; any
  `ANTHROPIC_API_KEY` is removed before each run.
- Each step gives Claude only that step's tools (`tools/flow_mcp.py`, which calls `POST /api/flow/call`). Claude
  can't touch other files or run commands.
- Everything that happens is written to `logs/activity <date>.log`. Open it from **Log** at the top.

## Files

| File | What |
|---|---|
| `flow.py` | the pipeline: folder scan, Claude describe and organise, sort and undo, templates, building reels |
| `tools/flow_mcp.py` | the tool bridge Claude talks to |
| `studio.py`, `studio.html` | the Reel Studio server and editor, copied from Reel Studio, with the Steps tab added. Port 8790 here |
| `flow_state.json` | where you are in the steps (the folder, the clip notes, the plan, the inspirations, the reels made) |
