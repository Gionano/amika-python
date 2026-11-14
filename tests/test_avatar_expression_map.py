import pytest

from amika.avatar.expression_map import (
    COSTUME_TOGGLES, EMOTION_MAP, INTENSITY_MULTIPLIER, VALID_EMOTIONS, expression_selection,
    resolve_emotion,
)


def test_original_thirteen_tones_have_independent_expression_intensity_mapping():
    assert len(VALID_EMOTIONS) == 13
    assert set(VALID_EMOTIONS) == set(EMOTION_MAP)
    assert EMOTION_MAP["senang"] == {"expression": "星星眼", "intensity": "tinggi"}
    assert EMOTION_MAP["kagum"] == EMOTION_MAP["senang"]
    assert EMOTION_MAP["netral"]["expression"] is None
    assert INTENSITY_MULTIPLIER == {"tinggi": 1.6, "sedang": 1, "rendah": .5}


@pytest.mark.parametrize("unknown", [None, {}, "joy", "翅膀", "Sayap", "netral "])
def test_unknown_or_costume_tone_selects_neutral(unknown):
    assert resolve_emotion(unknown) == EMOTION_MAP["netral"]


def test_manual_costume_toggles_never_enter_llm_emotion_vocabulary():
    assert len(COSTUME_TOGGLES) == 9
    assert not {toggle["name"] for toggle in COSTUME_TOGGLES} & set(VALID_EMOTIONS)
    assert next(toggle for toggle in COSTUME_TOGGLES if toggle["name"] == "翅膀")["label"] == "Sayap"
    with pytest.raises(TypeError):
        EMOTION_MAP["senang"]["expression"] = "翅膀"
    with pytest.raises(TypeError):
        COSTUME_TOGGLES[0]["name"] = "senang"


@pytest.mark.parametrize("name", [None, "neutral", "netral"])
def test_exact_reference_neutral_selections_clear(name):
    assert expression_selection(name) is None


@pytest.mark.parametrize("name", ["Neutral", "neutral ", "wink", "\u7fc5\u8180", "x" * 256])
def test_non_neutral_names_remain_exact_catalogue_selections(name):
    assert expression_selection(name) == name


@pytest.mark.parametrize("name", [True, 0, {}, [], "", "bad\0name", "\ud800", "x" * 257,
                                 "\u7fc5" * 86])
def test_expression_selection_rejects_malformed_or_unbounded_commands(name):
    with pytest.raises(ValueError):
        expression_selection(name)
