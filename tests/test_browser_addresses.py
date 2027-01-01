"""Which addresses @browser may open or call: none that it made up."""

from __future__ import annotations

import pytest

from agentforge.browser.addresses import address, is_named, named_addresses

SITE = "https://www.shop.example.com"


@pytest.mark.parametrize(
    ("text", "url", "named"),
    [
        (f"Test {SITE}.", f"{SITE}/", True),
        (f"Test {SITE}.", f"{SITE}/api/", False),
        ("Does shop.example.com work?", SITE, True),
        (f"Open {SITE}/cart, please", f"{SITE}/cart/?a=1", True),
        (f"Open {SITE}/cart", f"{SITE}/carts", False),
        (f"Open {SITE}/cart", "https://other.example.com/cart", False),
        # A path counts on every host, as in "on <site>: 1. /windows: click ...".
        (f"On {SITE}\n1. /windows: click it", f"{SITE}/windows", True),
        ("check that `POST /api/orders` answers 401", f"{SITE}/api/orders", True),
        # What lies below a named path was asked for too.
        ("test the API under /api/orders", f"{SITE}/api/orders/5", True),
        ("login and/or logout", f"{SITE}/or", False),
        ("the page at localhost:4321", "http://localhost:4321/", True),
        ("the page at localhost:4321", "http://localhost:8200/", False),
        ("", f"{SITE}/", False),
    ],
)
def test_what_the_user_named(text, url, named):
    assert is_named(address(url), named_addresses(text)) is named
