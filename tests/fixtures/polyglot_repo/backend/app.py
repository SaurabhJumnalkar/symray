from backend.helper import build_greeting


def greet(name: str) -> str:
    return build_greeting(name)


if __name__ == "__main__":
    greet("world")
