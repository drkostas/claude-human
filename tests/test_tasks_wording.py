"""by_hand: a text that tells the person to act by hand is found; a question, a quote and a sentence
where someone else acts are not."""
import pytest

from claude_human.tasks import HandAsk, by_hand, hand_ask


def test_instructions_to_act_by_hand_are_found():
    for text in ("Open the settings page, sign in with your password and tap the Finder.",
                 "Please sign in to the browser.",
                 "Can you plug the cable back in?",
                 "1. Go to Settings. 2. Tap Allow.",
                 "The check failed. Then restart the Mac.",
                 "You need to type the code on the TV."):
        assert by_hand(text), text


def test_questions_quotes_and_others_acting_pass():
    for text in ("Which account should the assistant use?",
                 "Should I open a pull request for it?",
                 'The tool refused it: "open the page and tap Allow" is not an ask.',
                 "Do you want the firewall turned on?",
                 "The assistant opened the page and typed nothing.",
                 ""):
        assert by_hand(text) is None, text


def test_open_as_an_adjective_is_not_an_ask():
    for text in ("Open items, each with its date.",
                 "Open questions for the next round.",
                 "Open pull requests are listed below.",
                 "Open question: which account should the assistant use?"):
        assert by_hand(text) is None, text
    for text in ("Open the items page.",
                 "Open Settings and turn it off.",
                 "Please open your tasks.",
                 "You need to open the question."):
        assert by_hand(text), text


def test_the_sentence_found_is_returned_and_the_verbs_can_be_given():
    assert by_hand("All fine. Open the page now.") == "Open the page now."
    assert by_hand("Feed the cat.", verbs=("feed",)) == "Feed the cat."


def test_a_place_before_the_verb_is_still_an_ask():
    said = ("In the app on your phone, open the page I sent (the folded one) and pinch in, then "
            "spread your fingers. How did it feel?")
    assert (by_hand(said) or "").startswith("In the app on your phone")
    assert by_hand("On the Mac, sign in to the browser.")


def test_gestures_are_asks():
    for text in ("Pinch in to fold one level, and spread your fingers to open one.",
                 "Spread your fingers on the page.",
                 "Swipe left on the card.",
                 "Scroll to the end of the page.",
                 "Drag the slider to the right.",
                 "Long-press the icon."):
        assert by_hand(text), text


def test_a_place_with_someone_else_acting_is_not_an_ask():
    for text in ("In the log, the deploy opened a pull request.",
                 "On the phone, the app shows the new level.",
                 "In the test, the page scrolls to the end by itself."):
        assert by_hand(text) is None, text


def test_hand_ask_names_the_verb_and_keeps_the_quotation():
    found = hand_ask('Press "Decline": nothing needs your Photos.')
    assert found == HandAsk(sentence='Press "Decline": nothing needs your Photos.', verb="Press")
    found = hand_ask("All fine. Please press Decline (Don't Allow): nothing needs your Photos.")
    assert found.verb == "press"
    assert found.sentence == "Please press Decline (Don't Allow): nothing needs your Photos."
    assert by_hand('Press "Decline": nothing needs your Photos.') == 'Press "Decline": nothing needs your Photos.'


def test_a_recommendation_of_a_choice_is_not_an_ask():
    for text in ("Decline on this approval is the right answer.",
                 "Decline is the right answer, nothing needs your Photos."):
        assert hand_ask(text) is None, text


def test_the_verb_is_given_as_written_with_single_spaces():
    assert hand_ask("You need to sign   in to the browser.").verb == "sign in"
    assert hand_ask("In the app on your phone, Open the page.").verb == "Open"
    assert hand_ask("Feed the cat.", verbs=("feed",)).verb == "Feed"


def test_a_quotation_at_the_start_of_the_sentence_found_is_kept():
    said = 'The tool said "done". "Allow" then tap it.'
    assert by_hand(said) == '"Allow" then tap it.'


def test_a_question_that_offers_the_askers_own_act_is_not_an_ask():
    for text in ("Five reply fixes, before and after. Open the PR?", "Open the PR?", "Install the update now?"):
        assert hand_ask(text) is None, text
    for text in ("Could you press Decline?", "Can you open the page?", "Please open the page?"):
        assert hand_ask(text), text
    assert hand_ask("Open the PR.") is not None


def test_a_verb_used_as_a_label_is_not_an_ask():
    for text in ("Open, each with a date:", "Open: the list below", "Still waiting. Open, each with a date:\n1. a\n2. b"):
        assert hand_ask(text) is None, text
    for text in ("Open the WFM page", "Open WFM", "Please open, then wait", "Please sign in", "Could you open, please?"):
        assert hand_ask(text), text


def test_a_report_that_opens_on_a_verb_is_not_an_ask():
    assert hand_ask("Run from this Mac against staging at the same load, both test files passed 19 of 19") is None
    for text in ("Run the tests, then press Decline", "Run it again and tell me what it printed",
                 "Open the page, then tap Send"):
        assert hand_ask(text), text


def test_a_question_about_the_writers_own_act_is_not_an_ask():
    for text in ("Open a pull request for the confidence fix?",
                 "Run the migration now, then the checks?",
                 "Install the update on the second machine?"):
        assert by_hand(text) is None, text
    # a touch only the reader can do stays an ask when it is put as a question
    for text in ("Tap Allow?", "Press Decline on the phone?", "Long press the left button?", "Swipe up to unlock?",
                 "Click Save?", "Double-tap the card?"):
        assert by_hand(text) is not None, text
    # asking the reader outright still counts, as does a statement that begins the same way
    assert by_hand("Can you open the settings page?") is not None
    assert by_hand("Open the lid, then double-tap the button") is not None
    assert by_hand("Open a pull request for the fix.") is not None
    assert hand_ask("Open the page. Is that fine?").verb == "Open"


def test_a_description_of_a_control_is_not_an_ask():
    for text in ("Long press turns everything off.",
                 "Press is not needed here.",
                 "Tap does nothing while the lock is on.",
                 "Which setting? Long press turns the lights on, and a double tap dims them."):
        assert by_hand(text) is None, text
    # the same verbs followed by what to act on stay instructions
    assert by_hand("Long press the left button.") is not None
    assert by_hand("Press Decline.") is not None


@pytest.mark.parametrize("text", [
    "- run-club names two of its members.",
    "- run-dj names two of its members.",
    "run-club has two members",
    "run-club-2 has two members",
    "Open-source projects keep their own pages.",
    "You can open it again at any time.",
    "It does not open by itself, and you can open it again at any time.",
    "You can install it again later.",
])
def test_a_hyphenated_name_and_what_stays_possible_are_not_asks(text):
    assert hand_ask(text) is None


@pytest.mark.parametrize("text, verb", [
    ("Run the club script.", "Run"),
    ("Long-press the icon.", "Long-press"),
    ("You can open the page now.", "open"),
    ("You can open the page again and tap Allow at any time.", "open"),
    ("You can open it again later, but please tap Allow.", "open"),
    ("Can you open it again later?", "open"),
    ("Please open it again.", "open"),
    # a first act that is put off is still an act for the reader
    ("You can install it whenever you like.", "install"),
    ("You can install the app at any time.", "install"),
    ("You can tap Allow later.", "tap"),
    ("You can paste the token at any time.", "paste"),
    ("You can run the installer later.", "run"),
    ("You can unlock the Mac whenever you want.", "unlock"),
    ("You can restart the Mac later.", "restart"),
    # and a compound that joins two acts is no name
    ("Press-and-hold the button.", "Press"),
    ("Tap-and-hold the icon.", "Tap"),
    ("Drag-and-drop the file into the window.", "Drag"),
    ("Click-through to the settings.", "Click"),
    # with no word between the two acts either
    ("Tap-hold the icon.", "Tap"),
    ("Press-hold the button.", "Press"),
    ("Click-drag the file into the window.", "Click"),
    ("Drag-drop the file.", "Drag"),
    ("Swipe-dismiss any card.", "Swipe"),
    ("Open-tap Settings.", "Open"),
    ("Unplug-replug the cable.", "Unplug"),
])
def test_an_act_beside_a_name_or_a_later_time_is_still_an_ask(text, verb):
    assert hand_ask(text).verb == verb
