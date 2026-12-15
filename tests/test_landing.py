"""Check the public home page.

Request the site root through the shared public page fixture.
"""


def test_home(public_page):
    public_page("/")
