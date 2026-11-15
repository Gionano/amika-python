"""Reference photo routing excludes incidental photos and substring collisions."""

import pytest

from amika.pap.contracts import PapError
from amika.pap.intent import PhotoIntent, detect_selfie_intent
from amika.pap.moderation import check_moderation


@pytest.mark.parametrize('text', ['pap dong sayang', 'PAP!', 'coba pap', 'minta foto dong',
    'fotoin dirimu lagi santai', 'selfie sekarang', 'kirim gambarmu dong', 'kirim fotomu dong',
    'bagi fotomu dong', 'selfienya dong', 'papnya sekarang', 'minta fotonya', 'potret dirimu'])
def test_photo_intent(text):
    result = detect_selfie_intent(text)
    assert result and result.is_selfie and result.matched_keyword


@pytest.mark.parametrize('text', [None, 1, '', 'ke papua', 'papan tulis', 'fotokopi dokumen',
    'ambil foto layar aku dong', 'aku ambil foto kucingku ya', 'foto dongeng apa yang bagus?',
    'bagi fotografi tips', 'lihat kamu dong aku nonton film', 'kirim gambar kucing lucu',
    'kirim foto ibu ke aku', 'x' * 12001])
def test_incidental_photos_do_not_hijack_chat_or_vision(text):
    assert detect_selfie_intent(text) == PhotoIntent()


def test_explicit_selected_keywords_replace_defaults():
    selected = {'phrases': ['portrait please'], 'wordPatterns': [r'\bportrait\b']}
    assert detect_selfie_intent('portrait please', selected).matched_keyword == 'portrait'
    assert not detect_selfie_intent('pap', selected)
    with pytest.raises(PapError):
        detect_selfie_intent('pap', {'wordPatterns': ['(a+)+$']})


POLICY = {'forbiddenWords': ['darah', 'blood', 'kill', 'luka parah', 'bunuh', 'gore'],
          'compoundAllowlist': ['darah tinggi', 'tekanan darah', 'golongan darah', 'donor darah'],
          'refusalPhrases': ['Selected refusal.'], 'refusalEmotion': 'malu'}


@pytest.mark.parametrize('text', ['pap darah', 'foto dengan blood', 'pap pegang senjata dan bunuh',
    'pap luka parah', 'pap k1ll', 'pap g-o-r-e', 'pap b l o o d'])
def test_selected_content_policy(text):
    result = check_moderation(text, POLICY)
    assert result['blocked'] and result['refusal_text'] == 'Selected refusal.'
    assert result['emotion'] == 'malu'


@pytest.mark.parametrize('text', ['pap dong', 'pakai skill baru', 'skillnya bagus',
    'pap sambil minum teh darah tinggi', 'cek tekanan darah', 'golongan darah kamu apa?',
    'habis donor darah nih'])
def test_policy_boundaries_and_selected_compounds(text):
    assert not check_moderation(text, POLICY)['blocked']


def test_allowed_compound_does_not_hide_a_second_forbidden_occurrence():
    assert check_moderation('habis donor darah, pap berlumuran darah', POLICY)['blocked']


def test_no_invented_policy_or_implicit_sensitive_words():
    assert not check_moderation('nude bikini', POLICY)['blocked']
    assert not check_moderation('blood gore')['blocked']
