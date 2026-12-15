"""Run after building ui with Python Playwright and Chromium installed."""

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from playwright.sync_api import Page, Playwright, expect, sync_playwright

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests import run


def seed() -> tuple[dict[str, Any], dict[str, Any]]:
    from app import auth, ctx, db, jobs, render

    db.init()
    render.install_fonts()
    with ctx.as_user(auth.local_user().id):
        failed = jobs.create(
            {"type": "file", "name": "Stopped upload"}, {}, enqueue=False
        )
        failed.update(
            status="error", stage="Stopped", error="Nepali speech model unavailable"
        )
        jobs.save(failed)
        job = jobs.create({"type": "file", "name": "Test video"}, {}, enqueue=False)
        folder = Path(job["dir"])
        src = folder / "video.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=s=640x360:r=24",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440",
                "-t",
                "3",
                str(src),
            ],
            check=True,
        )
        (folder / "words.json").write_text(
            '[{"w":"Orbit","s":0.1,"e":2.0}]', encoding="utf-8"
        )
        clip: dict[str, Any] = {
            "id": "clip01",
            "title": "Orbit",
            "description": "",
            "hook": "",
            "hashtags": [],
            "score": 90,
            "start": 0,
            "end": 3,
            "captions": True,
            "look": job["options"]["look"],
        }
        job.update(
            status="done",
            duration=3,
            width=640,
            height=360,
            source_path=str(src),
            clips=[clip],
        )
        jobs.render_one(job, clip, [{"w": "Orbit", "s": 0.1, "e": 2.0}])
        assert clip["status"] == "done", clip.get("error")
        jobs.save(job)
        db.engine.dispose()
        return job, failed


def check(page: Page, job: dict[str, Any], failed: dict[str, Any]) -> None:
    import cv2

    def frame() -> cv2.typing.MatLike:
        video = cv2.VideoCapture(str(Path(job["dir"]) / "clips" / "clip01.mp4"))
        try:
            ok, image = video.read()
            assert ok and image.shape[:2] == (1920, 1080)
            return image
        finally:
            video.release()

    def click(name: str) -> None:
        page.get_by_role("button", name=name, exact=True).click()

    page.goto("/app/creators")
    click("Add Your First Creator")
    page.locator("#creator-name").fill("QA Orbit")
    click("Create Creator")
    expect(page.locator("#creator-channel")).to_be_focused()
    page.locator("#creator-channel").fill("https://twitch.tv/qa_orbit")
    click("Create Creator")
    expect(page.get_by_text("QA Orbit", exact=True)).to_be_visible()
    page.reload()
    click("Edit QA Orbit")
    page.locator("#creator-name").fill("Orbit edited")
    page.locator("#creator-channel").fill("https://twitch.tv/qa_new")
    click("Save Changes")
    expect(page.get_by_text("Orbit edited", exact=True)).to_be_visible()
    page.reload()
    click("Edit Orbit edited")
    expect(page.locator("#creator-channel")).to_have_value("https://twitch.tv/qa_new")
    print("Creator create, reload and edit passed")

    campaign = page.evaluate("""async () => (await fetch('/api/campaigns', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({name:'Orbit brief', brief:'First brief', ready:true})})).json()""")
    page.goto("/app/campaigns")
    page.get_by_role("tab", name="My campaigns").click()
    click("Details")
    page.locator(".campaign-detail-body").get_by_role("button", name="Edit").click()
    page.locator("textarea").first.fill("Updated brief")
    click("Save campaign")
    expect(page.locator(".campaign-brief")).to_have_text("Updated brief")
    page.get_by_label("Use this campaign for a streamer").select_option(
        label="Orbit edited"
    )
    with page.expect_response(lambda r: r.url.endswith("/use")) as linked:
        click("Use for this streamer")
    assert linked.value.json()["creator"]["campaign_use"] == campaign["key"]
    print("Campaign edit and assignment passed")

    page.goto("/app/inbox")
    expect(page.get_by_text(failed["error"])).to_be_visible()
    page.goto("/app/studio?job=" + failed["id"])
    expect(page.get_by_text(failed["error"])).to_be_visible()
    expect(page.get_by_label("Seek video")).to_be_disabled()
    page.goto("/app/studio?job=" + job["id"] + "&clip=clip01")
    expect(page.get_by_label("Seek video")).to_be_enabled()
    page.get_by_label("Seek video").click()
    expect(page.get_by_text("Playhead: 0:01")).to_be_visible()
    previous = frame()
    for version in (2, 3):
        if version == 2:
            page.locator("#brand-overlay").fill("@Orbit")
        else:
            page.locator("#reframe").check()
        with page.expect_response(lambda r: r.request.method == "PATCH") as result:
            click("Save changes")
        assert result.value.ok, result.value.text()
        deadline = time.monotonic() + 60
        while True:
            clip = page.request.get("/api/jobs/" + job["id"]).json()["clips"][0]
            assert clip["status"] != "error" and time.monotonic() < deadline, clip
            if clip["status"] == "done" and clip["version"] == version:
                break
            time.sleep(0.5)
        current = frame()
        delta = cv2.absdiff(previous, current)
        if version == 2:
            assert delta[70:150, 300:780].mean() > 1
        else:
            assert delta[250:550].mean() > 10
        previous = current
        expect(page.get_by_role("button", name="Download clip")).to_be_enabled()
        page.reload()
        expect(page.locator("#brand-overlay")).to_have_value("@Orbit")
        assert page.locator("#reframe").is_checked() == (version == 3)
        ass = (Path(job["dir"]) / "clips" / "clip01.ass").read_text(encoding="utf-8")
        assert "@Orbit" in ass and "ORBIT" in ass.upper().replace("@ORBIT", ""), ass[
            -600:
        ]
    print("Stopped job, seeking and real Studio rerenders passed")

    page.goto("/app/settings")
    events = page.locator('section[aria-labelledby="webhook-title"] .chip')
    expect(events).to_have_count(4)
    for event in events.all():
        if event.get_attribute("aria-pressed") == "true":
            event.click()
    for _ in range(2):
        with page.expect_response(
            lambda r: r.request.method == "PUT" and r.url.endswith("/api/settings")
        ) as saved:
            click("Save Webhooks")
        assert saved.value.ok
        payload = saved.value.request.post_data_json
        assert isinstance(payload, dict) and payload["webhook_events"] == []
        page.reload()
        expect(events).to_have_count(4)
        for event in events.all():
            expect(event).to_have_attribute("aria-pressed", "false")
    print("Empty notification selection survived two saves")
    page.route(
        "**/api/discover/famous", lambda route: route.fulfill(json={"creators": []})
    )
    page.route("**/api/discover/live?*", lambda route: route.abort())
    page.goto("/app/discover")
    expect(
        page.get_by_text("Live listings are unavailable", exact=False)
    ).to_be_visible()
    empty = page.get_by_text("Nobody is live", exact=False)
    expect(empty).to_have_count(0)
    page.route(
        "**/api/discover/live?*", lambda route: route.fulfill(json={"streams": []})
    )
    click("Retry")
    expect(empty).to_be_visible()
    print("Offline discovery and successful empty retry passed")


def check_navigation(page: Page) -> None:
    page.goto("/signup")
    response = page.request.post(
        "/api/auth/signup",
        headers={"Origin": page.url.split("/signup")[0]},
        data={"email": "member@example.test", "password": "Test-account-7263"},
    )
    assert response.ok, response.text()
    page.goto("/app")
    expect(page.get_by_text("Ask your administrator", exact=False)).to_be_visible()
    page.get_by_role("button", name="Account").click()
    expect(page.get_by_role("menuitem", name="Sign out")).to_be_visible()
    expect(page.get_by_role("menu")).to_contain_text("member@example.test")
    expect(page.get_by_role("menu")).to_contain_text("Member")
    expect(page.locator('a[href="/admin"]')).to_have_count(0)
    admin_calls: list[str] = []
    page.on(
        "request",
        lambda r: (
            admin_calls.append(r.url)
            if r.url.endswith(("/api/admin/overview", "/api/storage", "/api/speech"))
            else None
        ),
    )
    page.evaluate(
        "history.pushState({}, '', '/admin'); dispatchEvent(new PopStateEvent('popstate'))"
    )
    expect(page.get_by_text("Only administrators", exact=False)).to_be_visible()
    assert not admin_calls, admin_calls
    page.get_by_role("link", name="Back to dashboard").click()
    expect(page.get_by_text("Get set up")).to_be_visible()
    failures: list[str] = []
    tabs = [page.context.new_page() for _ in range(4)]
    for tab in tabs:
        tab.on(
            "response", lambda r: failures.append(r.url) if r.status == 429 else None
        )
        tab.goto("/app", wait_until="commit")
    for tab in tabs:
        expect(tab.get_by_role("button", name="Account")).to_be_visible()
        tab.goto("/app/creators")
        expect(tab.get_by_text("New Creator")).to_be_visible()
        tab.go_back()
        expect(tab.get_by_text("Get set up")).to_be_visible()
        tab.close()
    assert not failures, failures
    page.route("**/assets/*.js", lambda route: route.abort())
    page.goto("/app")
    expect(page.locator("#load-error")).to_be_visible()
    page.unroute("**/assets/*.js")
    page.locator("#load-error button").click()
    expect(page.get_by_text("Get set up")).to_be_visible()
    print("Member links, four cached tabs, Back and script failure recovery passed")


def main() -> None:
    with tempfile.TemporaryDirectory() as temp, sync_playwright() as pw:
        folder = Path(temp)
        (folder / "campaigns.html").write_text("", encoding="utf-8")
        log = folder / "server.log"
        env = run._base_env(folder, log, run._pick_port(8871))
        env.update(
            CLIPGRID_ACCOUNTS="0",
            CLIPGRID_FETCH_MODEL="0",
            CLIPGRID_FIXTURES=temp,
            DATABASE_URL=f"sqlite:///{folder.as_posix()}/test.db",
        )
        os.environ.update(env)
        job, failed = seed()
        for accounts in ("0", "1"):
            env.update(CLIPGRID_ACCOUNTS=accounts, CLIPGRID_VERIFY_EMAIL="0")
            run_phase(pw, env, log, job, failed)


def run_phase(
    pw: Playwright,
    env: dict[str, str],
    log: Path,
    job: dict[str, Any],
    failed: dict[str, Any],
) -> None:
    with log.open("w") as out:
        server = run.start_server(env, log, out)
        try:
            assert run.wait_ready(server, log, env["CLIPGRID_PUBLIC_URL"])
            browser = pw.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"))
            context = browser.new_context(base_url=env["CLIPGRID_PUBLIC_URL"])
            page = context.new_page()
            page.set_default_timeout(8000)
            try:
                if env["CLIPGRID_ACCOUNTS"] == "1":
                    check_navigation(page)
                else:
                    check(page, job, failed)
            except Exception:
                print(page.locator("body").inner_text()[-1000:])
                raise
            finally:
                browser.close()
        finally:
            run.stop_server(server)


if __name__ == "__main__":
    main()
