"""The check in conftest.py reads every page the suite does; this proves it can say no."""

import pytest
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient

GOOD = (
    '<div class="panel scroll" tabindex="0" role="region" aria-label="Sales"><table></table></div>'
)


@pytest.mark.parametrize(
    "lost", [' tabindex="0"', ' role="region"', ' aria-label="Sales"', "Sales"]
)
def test_a_scroll_region_without_its_attributes_is_refused(lost):
    app = FastAPI()
    app.get("/good", response_class=HTMLResponse)(lambda: GOOD)
    app.get("/bad", response_class=HTMLResponse)(lambda: GOOD.replace(lost, ""))
    app.get("/twice", response_class=HTMLResponse)(lambda: GOOD * 2)
    client = TestClient(app)
    assert client.get("/good").status_code == 200
    for path in ("/bad", "/twice"):
        with pytest.raises(AssertionError):
            client.get(path)
