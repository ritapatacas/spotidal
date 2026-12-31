"""Progress of the long steps, shown by whoever is running them: tqdm bars in the
command line, one widget in the Textual screen."""
from tqdm import tqdm

from .text import Text as t


class Terminal:
    def bar(self, description, total, writing=False):
        return tqdm(desc=t.busy(description), total=total)

    def write(self, text):
        tqdm.write(text)


_display = Terminal()


def use(display):
    global _display
    _display = display


def bar(description, total, writing=False):
    """A context manager with `update(n)`. `writing`: TIDAL is being changed."""
    return _display.bar(description, total, writing)


def write(text):
    """Print a line without breaking the bar."""
    _display.write(text)
