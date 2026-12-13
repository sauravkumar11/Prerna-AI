# -*- coding: utf-8 -*-
"""/tts answered 422 for [PLAYFUL] / [CARING] / [SHY] replies because the API
model's emotion whitelist (added in 5eadf3c) had drifted from the emotions the
persona prompt and voice.tts actually use - so those replies (e.g. the
wake-word "Haan Saurav?") lost their voice. This keeps the two lists in sync."""

import pytest
from pydantic import ValidationError

from app.models import TTSRequest
from voice.tts import EMOTION_STYLES


@pytest.mark.parametrize("emotion", sorted(EMOTION_STYLES))
def test_every_voice_emotion_is_accepted_by_the_api_model(emotion):
    assert TTSRequest(message="hi", emotion=emotion).emotion == emotion


@pytest.mark.parametrize("emotion", ["PLAYFUL", "CARING", "SHY", "playful"])
def test_persona_emotions_are_accepted(emotion):
    assert TTSRequest(message="Haan Saurav?", emotion=emotion).emotion == emotion.upper()


def test_unknown_emotion_is_still_rejected():
    with pytest.raises(ValidationError):
        TTSRequest(message="hello", emotion="INVALID")
