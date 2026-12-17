"""Valid requests for tests that vary one or more public inputs."""

from execit import Message, Request, Target


def make_request(**changes):
    values = dict(request_id="request-1", target=Target("openai", "model"),
                  messages=(Message("user", "hello"),), credential="key-ref", constraints=())
    values.update(changes)
    return Request(**values)
