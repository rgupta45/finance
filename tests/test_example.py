from finance import hello


def test_hello():
    assert hello() == "Hello, world!"
    assert hello("Rohan") == "Hello, Rohan!"
