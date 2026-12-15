"""Test the resources and edits used by Studio.

Fetch each template font and reopen an edited clip to check which fields
persisted.
"""

from app import auth, ctx, jobs, templates


def test_template_fonts(page_client):
    for name in templates.FONTS.values():
        response = page_client.get("/fonts/" + name)
        assert response.status_code == 200, name
        assert response.headers["content-type"] == "font/ttf"
        assert response.content


def test_edit_and_reopen(page_client):
    assert page_client.get("/app/styles?job=example").status_code == 200
    with ctx.as_user(auth.local_user().id):
        job = jobs.create({"type": "file", "name": "example.mp4"}, {}, enqueue=False)
        job["clips"] = [
            {
                "id": "clip",
                "title": "Before",
                "description": "Keep",
                "start": 2,
                "end": 6,
                "status": "done",
            }
        ]
    url = "/api/jobs/" + job["id"]
    response = page_client.patch(url + "/clips/clip", json={"title": "After"})
    assert response.status_code == 200, response.text
    clip = page_client.get(url).json()["clips"][0]
    assert (clip["title"], clip["description"], clip["start"]) == ("After", "Keep", 2)
