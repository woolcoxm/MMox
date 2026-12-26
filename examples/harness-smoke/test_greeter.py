from greeter import celebrate, farewell, cheer, greet


def test_greet():
    assert greet("Mox") == "Hello, Mox!"


def test_farewell():
    assert farewell("Mox") == "Goodbye, Mox!"


def test_celebrate():
    assert celebrate("Mox") == "Hooray, Mox!"


def test_cheer():
    assert cheer("Mox") == "Mox, you got this!"
