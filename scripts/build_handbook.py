"""Build the standalone site with markdown-it-py. See CONTRIBUTING.md."""

import re
import sys
from html import escape, unescape
from pathlib import Path
from re import Match
from urllib.parse import urlsplit

from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "handbook"
REPO = "https://github.com/Aashish-po/clip-grid"
Guide = tuple[str, str] | tuple[str, str, str]
GroupPages = dict[str, Guide]
GROUPS: dict[str, GroupPages] = {
    "Make clips": {
        "quickstart": (
            "Run ClipGrid locally",
            "Install the app, launch it again tomorrow and create a desktop shortcut.",
        ),
        "first-clip": (
            "Your first clip",
            "Start with one recording. Follow it from the Dashboard to a finished MP4.",
        ),
        "studio": (
            "Editor & Library",
            "Change the framing, save a caption style and find an earlier render.",
        ),
        "live": (
            "Live streams & creators",
            "Catch the last 30, 60 or 90 seconds and save the channel for next time.",
        ),
        "gaming": (
            "Gaming mode",
            "Keep the facecam in view and use chat activity to find highlights.",
            "GAMING.md",
        ),
    },
    "Set up & publish": {
        "speech": (
            "Speech downloads",
            "Get the files that turn speech into timed words for captions.",
        ),
        "ai": (
            "AI providers & per-task models",
            "Choose a local or cloud model for scoring and writing, then test it.",
        ),
        "campaigns": (
            "Campaigns",
            "Save a brief, check the terms and match it to a creator.",
        ),
        "apps": (
            "Connect accounts",
            "Authorize YouTube Shorts, Instagram Reels or TikTok.",
        ),
        "scheduler": (
            "Posting & scheduling",
            "Queue a clip now, choose a future time or check a delivery.",
        ),
        "webhooks": (
            "Webhooks & alerts",
            "Send a test message to Discord, Telegram or your own workflow.",
        ),
    },
    "Run a server": {
        "admin": (
            "Accounts & admin access",
            "Manage storage and permissions on your computer or a shared instance.",
        ),
        "deploy": (
            "Deployment",
            "Set up Docker, HTTPS, backups and an optional GPU worker.",
            "DEPLOY.md",
        ),
        "architecture": (
            "Architecture",
            "Follow a video through the Python workers, database and renderer.",
            "architecture.md",
        ),
    },
    "Work on ClipGrid": {
        "readme": (
            "Project overview",
            "Read the README for features, requirements, configuration and project layout.",
            "README.md",
        ),
        "frontend": (
            "Frontend",
            "Run Vite, check app routes and test a production build.",
            "ui/README.md",
        ),
        "agents": (
            "Contributor & AI assistant guide",
            "Read AGENTS.md before changing how the app handles media or user data.",
            "AGENTS.md",
        ),
        "contributing": (
            "Contributing",
            "Set up a development environment and check a change before review.",
            "CONTRIBUTING.md",
        ),
        "pull-request": (
            "Pull request checklist",
            "Describe the change, show how you tested it and include relevant screenshots.",
            ".github/PULL_REQUEST_TEMPLATE.md",
        ),
        "conduct": (
            "Code of conduct",
            "Read the community standards and learn how to raise a concern.",
            "CODE_OF_CONDUCT.md",
        ),
    },
    "Privacy & permissions": {
        "privacy": (
            "Privacy",
            "Check what stays on the host and what connected services receive.",
            "PRIVACY.md",
        ),
        "security": (
            "Security",
            "Check supported versions and report a concern privately.",
            "SECURITY.md",
        ),
        "license": (
            "MIT license",
            "Read the terms for using and distributing the source code.",
            "LICENSE",
        ),
        "trademarks": (
            "Trademark policy",
            "Check the rules for using the ClipGrid name, logo and brand assets.",
            "TRADEMARKS.md",
        ),
    },
}
PAGES: GroupPages = {
    key: data for group in GROUPS.values() for key, data in group.items()
}
SOURCES: dict[str, str] = {
    data[2]: key for key, data in PAGES.items() if len(data) == 3
}
MD = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])


def reference(source: str) -> str:
    text = (ROOT / source).read_text(encoding="utf8")
    if source == "LICENSE":
        return f'<pre class="license">{escape(text)}</pre>'
    text = re.sub(r"^# .+\n", "", text, count=1)
    text = re.sub(r"<!--(.*?)-->", r"\1", text, flags=re.DOTALL)
    tokens = MD.parse(text)
    for token in tokens:
        for child in token.children or []:
            if child.type not in ("link_open", "image"):
                continue
            attr = "src" if child.type == "image" else "href"
            target = child.attrGet(attr)
            if not isinstance(target, str):
                continue
            url = urlsplit(target)
            if url.scheme or not url.path:
                continue
            path = (
                (ROOT / source)
                .parent.joinpath(url.path)
                .resolve()
                .relative_to(ROOT)
                .as_posix()
            )
            if path in SOURCES:
                link = SOURCES[path] + ".html"
            elif child.type == "image":
                link = "../" + path
            else:
                link = f"{REPO}/blob/main/{path}"
            child.attrSet(attr, link + ("#" + url.fragment if url.fragment else ""))
    html = MD.renderer.render(tokens, MD.options, {})
    html = html.replace("<table>", '<div class="table" tabindex="0"><table>').replace(
        "</table>", "</table></div>"
    )
    html = re.sub(
        r"<li>\[ \] (.*?)</li>",
        r'<li><label><input type="checkbox"> \1</label></li>',
        html,
    )
    return re.sub(
        r'<pre><code class="language-mermaid">.*?</code></pre>',
        f'<p><a href="{REPO}/blob/main/{source}">View diagrams on GitHub</a></p>'
        r"<details><summary>Diagram source</summary>\g<0></details>",
        html,
        flags=re.DOTALL,
    )


def layout(title: str, description: str, content: str, home: bool = False) -> str:
    root = "" if home else "../"
    docs = "handbook/" if home else ""
    return f'''<!doctype html>
<!-- Generated by scripts/build_handbook.py -->
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)} | ClipGrid</title><meta name="description" content="{escape(description)}">
<link rel="icon" href="{root}ui/public/favicon.svg"><link rel="stylesheet" href="{docs}site.css">
</head><body id="top">
<a class="skip" href="#main">Skip to content</a>
<header><nav aria-label="Main"><a class="brand" href="{root}index.html"><img src="{root}ui/public/logo-light.svg" alt="ClipGrid home" width="145" height="40"></a>
<a href="{root}index.html#guide">All guides</a><a href="{docs}readme.html">README</a><a href="{REPO}">GitHub</a></nav></header>
<main id="main">{content}</main>
<footer><span>ClipGrid by <a href="https://github.com/Aashish-po">Aashish Paudel</a></span>
<a href="{docs}privacy.html">Privacy</a><a href="{docs}trademarks.html">Trademarks</a><a href="{REPO}/issues">Issues</a><a href="#top">Back to top</a></footer>
</body></html>
'''


def homepage() -> str:
    description = "Turn a recording or live stream into captioned vertical clips on your own computer."
    body = f"""<section class="intro"><div><small>ClipGrid handbook</small>
<h1>From a full stream<br>to a <em>short clip.</em></h1><p>{description}</p>
<div class="actions"><a class="button" href="handbook/quickstart.html">Install ClipGrid</a>
<a href="handbook/first-clip.html">Make a first clip &rarr;</a></div></div>
<a href="ui/public/preview.png"><img src="ui/public/preview.png" alt="ClipGrid workspace. Open the full-size preview."></a></section>
<section id="guide"><h2>All guides</h2>
<p>Already set up? Jump to <a id="shortcut" href="handbook/quickstart.html#shortcut">desktop shortcuts</a> or <a id="per-task-model" href="handbook/ai.html#per-task-model">per-task models</a>.</p>"""
    for group, pages in GROUPS.items():
        body += f'<section class="group"><h3>{escape(group)}</h3><div>'
        for key, (title, description_text, *_) in pages.items():
            body += f'<a class="row" id="{key}" href="handbook/{key}.html"><strong>{escape(title)}</strong><span>{escape(description_text)}</span></a>\n'
        body += "</div></section>"
    body += """</section><nav class="more" aria-label="Project details">
<a id="features" href="handbook/readme.html#core-features">Features</a>
<a id="pipeline" href="handbook/readme.html#how-it-works">Processing pipeline</a>
<a id="stack" href="handbook/architecture.html#system-overview">Tech stack</a></nav>"""
    return layout("Creator and developer guides", description, body, home=True)


def article(key: str, group: str, pages: GroupPages) -> str:
    title, intro, *source = pages[key]
    if source:
        content = reference(source[0])
        note = f'<a href="{REPO}/blob/main/{source[0]}">{source[0]} on GitHub</a>'
    else:
        content = (SITE / f"{key}.inc").read_text(encoding="utf8")
        note = 'App links use <a href="http://127.0.0.1:8090/app">the local server</a>. On a shared instance, open the same page on your host.'
    headings = []

    def heading(match: Match[str]) -> str:
        label = unescape(re.sub("<[^>]+>", "", match[2]))
        anchor = match[1] or re.sub(r"[^\w -]", "", label.lower()).replace(" ", "-")
        headings.append(f'<a href="#{anchor}">{escape(label)}</a>')
        return f'<h2 id="{anchor}">{match[2]}</h2>'

    content = re.sub(r'<h2(?: id="([^"]+)")?>(.*?)</h2>', heading, content)
    links = ""
    for name, data in pages.items():
        current = ' aria-current="page"' if name == key else ""
        links += f'<a href="{name}.html"{current}>{escape(data[0])}</a>\n'
    toc = (
        '<details class="contents"><summary>On this page</summary>'
        + "".join(headings)
        + "</details>"
        if headings
        else ""
    )
    index = list(PAGES).index(key)
    following = list(PAGES)[index + 1 : index + 2]
    next_link = "".join(
        f'<a href="{n}.html">Next &middot; {escape(PAGES[n][0])} &rarr;</a>'
        for n in following
    )
    body = f"""<div class="reader"><aside><nav aria-label="Related guides"><small>{escape(group)}</small>{links}</nav></aside>
<article><h1>{escape(title)}</h1><p class="lead">{escape(intro)}</p><div class="note">{note}</div>{toc}
{content}
<nav class="more" aria-label="Continue"><a href="../index.html#guide">All guides</a>{next_link}</nav></article></div>"""
    return layout(title, intro, body)


def build() -> None:
    files: dict[Path, str] = {ROOT / "index.html": homepage()}
    for group, pages in GROUPS.items():
        for key in pages:
            files[SITE / f"{key}.html"] = article(key, group, pages)
    for path, html in files.items():
        ids = re.findall(r' id="([^"]+)"', html)
        if len(set(ids)) != len(ids):
            raise ValueError(f"Duplicate anchor in {path.name}")
        for link in re.findall(r'(?:href|src)="([^"]+)"', html):
            url = urlsplit(link)
            if url.scheme:
                continue
            dest = (path.parent / url.path).resolve() if url.path else path
            if (dest not in files and not dest.is_file()) or (
                url.fragment and f'id="{url.fragment}"' not in files.get(dest, "")
            ):
                raise ValueError(f"{path.name} has a broken link to {link}")
    for path, html in files.items():
        if "--check" in sys.argv:
            if not path.exists() or path.read_text(encoding="utf8") != html:
                raise SystemExit(
                    f"Rebuild {path.name} with python scripts/build_handbook.py"
                )
        else:
            path.write_text(html, encoding="utf8", newline="\n")
    print(f"{len(files)} pages checked")


if __name__ == "__main__":
    build()
