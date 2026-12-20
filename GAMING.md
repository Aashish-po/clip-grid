# Gaming Mode

ClipGrid was originally built around spoken dialogue—reading transcripts to identify compelling moments. Gaming streams operate differently: they combine fast-paced 16:9 gameplay, a corner facecam overlay, and brief streamer reactions rather than continuous speech.

Four targeted adaptations make ClipGrid effective for gaming broadcasts:

---

## 1. Automatic Game Recognition (`app/games.py`)

ClipGrid identifies the active game across **23 supported titles**, including *Grand Theft Auto VI*, *Grand Theft Auto V*, *Grand Theft Auto IV*, *Grand Theft Auto: San Andreas*, *Fortnite*, *Minecraft*, *Valorant*, *League of Legends*, *Counter-Strike*, *Elden Ring*, *Palworld*, *Call of Duty*, *Helldivers 2*, *Cyberpunk 2077*, *Starfield*, *Black Myth: Wukong*, *Marvel Rivals*, *Overwatch 2*, *ARK*, *Dead by Daylight*, *Rocket League*, *Apex Legends*, and *PUBG*.

### Detection Priority Order

| Priority | Source | What ClipGrid Inspects |
| --- | --- | --- |
| **1** | **Creator Setup** | The `game` field configured on the creator's profile *(overrides all other signals)* |
| **2** | **Live Stream** | The active stream title |
| **3** | **Video / File** | The VOD title or uploaded filename |
| **4** | **Channel** | The channel or uploader name |

### How Game Context Changes Output

* **Game-Aware AI Prompting (`GAME_RULES` in `app/brain.py`):** Injects title-specific guidance so the model selects moments that make sense in context (e.g., clutches, jump scares, glitches, discoveries) and writes punchy 2–3 word hooks (`"1 VS 3"`, `"THE SHOT"`, `"HE GOT ME"`, `"CLUTCH"`) rather than generic summaries.
* **Enforced Game Hashtags (`_tidy` in `app/brain.py`):** Appends canonical game hashtags to every post regardless of what the LLM generates (e.g., `#GTA6`, `#GTA6Game`, `#ViceCity`, `#RockstarGames`, `#GTA6Launch` for *GTA VI*; `#GTA5`, `#GTAOnline`, `#GTA5RP` for *GTA V*).

> **Hint, Not a Filter:** Game detection enriches titles, hooks, and hashtags—it never blocks clip creation. If a stream is titled *GTA VI* while the creator is just chatting, ClipGrid still generates clips and tags them accordingly.

---

## 2. Bot-Resistant Crowd Counting (`app/live.py`)

On platforms like Twitch, a single viewer or bot can spam dozens of emote messages per second. Counting raw message volume makes spam look like genuine audience excitement.

ClipGrid's chat tracker (`_chat`) records **unique participant usernames** alongside message counts so reaction metrics measure real crowd size:

* **Spike Watcher (`_chat_spike`):** A message surge only registers as a spike when backed by a rise in distinct chatters.
* **Reaction Judge (`judge_signals`):** Evaluates how many *unique people* were active in each time slice, preventing bot storms from triggering false highlight clips.

## If participant names are unavailable

If participant names are unavailable from a chat source, ClipGrid falls back cleanly to raw message counting.

---

## 3. Facecam Detection & `gameplay` Layout (`app/facecam.py`)

Standard `blur` layouts shrink a 16:9 game feed into a narrow horizontal band—suitable for talking heads, but poor for gameplay. The **`gameplay` layout** center-crops the 16:9 game feed to fill a `1080×1920` vertical frame and pins the streamer's webcam to the top corner.

### How ClipGrid Locates the Webcam

ClipGrid isolates the webcam using **stationary border detection**—exploiting the fact that a webcam box has straight edges that never move, whereas in-game scenery and HUD elements constantly shift:

1. **Multi-Frame Sampling:** Samples frames across the video at `320×180` resolution and computes the median pixel change along every row and column to filter out transient motion.
2. **Candidate Rectangles:** Pairs prominent stationary lines with frame edges to form candidate boxes (supporting corner, edge-aligned, padded, square, and vertical webcams).
3. **Interior Motion Filtering:** Measures internal pixel variance to reject semi-transparent in-game HUD panels, minimaps, and chat boxes. *(On real test streams, genuine webcams measured `~4` in motion variance compared to `33–50` for translucent game HUD panels.)*
4. **Full-Resolution Refinement:** Snaps candidate borders to exact pixel coordinates on a full-resolution frame.

### Optional Single-Frame Vision Verification

* When an AI provider is configured, ClipGrid sends **one downscaled JPEG frame** per stream to confirm which detected rectangle contains a person (or to confirm that no webcam is present).
* If the AI provider is text-only, declines images, or returns invalid coordinates, ClipGrid relies purely on geometric border detection. Without an AI provider configured, zero image data leaves the machine.
* **Safe Fallback:** If no webcam is detected with high confidence, ClipGrid automatically falls back to the full-screen **`crop`** layout.

| Benchmark Case | Result |
| --- | --- |
| **Top-left webcam on a `1280×720` GTA V stream** | Detected at `289×162` with high confidence |
| **Bottom-right translucent HUD panel** | Rejected due to background gameplay motion |
| **Processing overhead** | `~1–4 seconds` once per video or stream |

---

## 4. Ad-Break & Static Screen Filtering (`app/quality.py`)

`app/quality.py` scans for prolonged static frames—such as commercial breaks, BRB screens, and static sponsor overlays—and discards any candidate clip that overlaps those segments.

---

## Scope & Limitations

* **Audio & Chat Driven:** ClipGrid evaluates transcripts, acoustic loudness, and chat velocity—it does not watch continuous gameplay video. Aside from the single frame used for webcam detection, it cannot visually recognize a headshot unless the streamer reacts verbally or chat spikes.
* **No Plot Awareness:** ClipGrid does not track in-game lore or quest states unless mentioned aloud.
* **Curated Game Registry:** Only titles registered in `GAMES` (`app/games.py`) receive specialized prompts and hashtags. Adding a new game requires adding a single entry to `GAMES`.

---

## Recommended Launch-Night Creator Configuration

For high-activity game launches, configure the creator profile (`app/creators.py`) with the following settings:

```json
{
  "style": "hype",
  "layout": "gameplay",
  "min_len": 15,
  "max_len": 60,
  "max_clips": 6,
  "min_score": 65,
  "auto_watch": false,
  "buffer_min": 10,
  "live_per_hour": 4,
  "ai_every_min": 3,
  "must_clip_min": 0,
  "min_gap_min": 2,
  "decide_mode": "both",
  "ai_only_on_spike": true
}

```

* **`min_score: 65`:** Lowered from the default `80` to capture fast-paced launch-night moments without over-filtering.
* **`CLIPGRID_LIVE_AI_TIMEOUT` (`45s` default in `app/config.py`):** Caps how long a single live AI evaluation can block. Because AI judging runs on a background thread, live transcription and manual `"clip that"` triggers continue uninterrupted even if an LLM call times out.

---

## Verification & Tests

Integration tests in `tests/test_games.py` verify game title detection, hashtag injection, and preservation of AI-generated tags against a running ClipGrid instance.
