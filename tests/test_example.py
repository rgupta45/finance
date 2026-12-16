from finance import goodbye, hello


def test_hello():
    assert hello() == "Hello, world!"
    assert hello("Rohan") == "Hello, Rohan!"


def test_goodbye():
    assert goodbye() == "Goodbye, world!"
