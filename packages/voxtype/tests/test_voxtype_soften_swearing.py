"""soften_swearing: "fucking" -> "freaking", "fuck" -> "hell", "shit" -> "stuff"."""

import pytest

from voxtype.config import Config
from voxtype.postprocess import soften_swearing


@pytest.mark.parametrize(
    ("said", "typed"),
    [
        ("I want the fucking markdown.", "I want the freaking markdown."),
        ("What the fuck?", "What the hell?"),
        ("Fucking hell, it broke.", "Freaking hell, it broke."),
        ("WHAT THE FUCK", "WHAT THE HELL"),
        ("this fuckin' thing", "this freaking thing"),
        ("move this shit over", "move this stuff over"),
        ("Shit, it failed.", "Stuff, it failed."),
        ("Fuck.", "Hell."),
        ("Oh shit, the build.", "Oh crap, the build."),
        ("oh, shit", "oh, crap"),
        ("Oh,  shit!", "Oh,  crap!"),
        ("this fuckin\u2019 thing", "this freaking thing"),
        ("nothing to change here", "nothing to change here"),
        ("Shitake and fuchsia stay.", "Shitake and fuchsia stay."),
    ],
)
def test_soften_swearing(said: str, typed: str) -> None:
    assert soften_swearing(said) == typed


def test_off_by_default_and_validated() -> None:
    assert Config().soften_swearing is False
    with pytest.raises(ValueError):
        Config(soften_swearing="yes").validate()  # also raises if built
