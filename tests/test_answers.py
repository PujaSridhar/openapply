"""One-time answers: office work and "have you worked or interviewed here before?" from your own facts."""

from openapply.agent import history_answer, plan_known
from openapply.apply import map_label
from openapply.models import Job


def job(company, source="greenhouse", url="https://example.com/1"):
    return Job(source=source, source_id="1", company=company, title="Data Engineer", url=url)


RESUME = "## Work Experience\n### AI Engineer | December 2026 – Present\nMeetstream.ai | Bengaluru\n" \
         "### Data Scientist | March 2026 – November 2026\nEnrich Technology | San Jose"


def field(label, options=("Yes", "No"), ref="f1"):
    return {"ref": ref, "type": "radio", "label": label, "required": True, "value": "",
            "options": [{"text": o, "ref": f"{ref}-{i}"} for i, o in enumerate(options)]}


def test_history_answer_only_when_set_and_never_for_past_employers():
    facts = {"new_to_company": "No", "history_except": ["Lindy AI"]}
    assert history_answer(job("Coinbase"), facts, RESUME) == "No"
    assert history_answer(job("Enrich Technology Inc"), facts, RESUME) == ""  # on your resume: yours
    assert history_answer(job("Lindy AI"), facts, RESUME) == ""  # you listed it
    assert history_answer(job("Coinbase"), {"new_to_company": "[fill in]"}, RESUME) == ""
    assert history_answer(job("Coinbase"), {}, RESUME) == ""


def test_history_question_is_answered_from_the_fact_only():
    q = field("Have you previously been employed by Coinbase or any of its subsidiaries?")
    steps, ask = plan_known([q], {"company_history": "No"}, {}, None)
    assert steps[0].action == "choose" and steps[0].value == "No"
    steps, ask = plan_known([q], {}, {}, None)  # not set: yours, never the model's guess
    assert steps[0].action == "leave" and not ask
    relative = field("Do you have a relative who previously worked at Coinbase?")
    steps, ask = plan_known([relative], {"company_history": "No"}, {}, None)
    assert steps[0].action == "leave"


def test_office_question_uses_office_work():
    assert map_label("Are you able to work on-site in our Bengaluru office 3 days a week?") == "office_work"
    assert map_label("Are you willing to relocate?") == "willing_to_relocate"
    q = field("Are you able to work on-site in our Bengaluru office 3 days a week?")
    steps, _ = plan_known([q], {"office_work": "Yes"}, {}, None)
    assert steps[0].action == "choose" and steps[0].value == "Yes"
    steps, ask = plan_known([q], {}, {}, None)
    assert steps[0].action == "leave" and not ask
