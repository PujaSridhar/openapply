"""Inbox status: hiring mail marks the right application, and only when it's sure."""

from openapply.db import DB
from openapply.models import Job
from openapply.report import gather, render_html
from openapply.tracker import Mail, match_application, process_mails


def job(n, company, title, **kw):
    return Job(source=kw.pop("source", "greenhouse"), source_id=str(n), company=company, title=title,
               url=kw.pop("url", f"https://example.com/{n}"), locations=["Bangalore"], **kw)


def mail(subject, body, sender="no-reply@greenhouse.io", name="Recruiting", mid=None, date="2026-12-22T10:00:00+00:00"):
    return Mail(mid or f"<{abs(hash((subject, body)))}@x>", date, name, sender, subject, body)


def setup(tmp_path, jobs, applied=(), filled=()):
    db = DB(tmp_path / "t.db")
    db.upsert_jobs(jobs)
    for j in applied:
        db.set_status(j.uid, "applied")
    for j in filled:
        db.add_event(j.uid, "agent", detail="ready: filled 12, left 2")
    return db


def test_role_picks_the_right_application_at_one_company(tmp_path):
    ds = job(1, "Coinbase", "Data Analytics Engineer")
    ml = job(2, "Coinbase", "Machine Learning Engineer, Risk")
    db = setup(tmp_path, [ds, ml], applied=[ds, ml])
    m = mail("Thank you for applying to Coinbase",
             "Thanks for applying for the Machine Learning Engineer role at Coinbase. We'll be in touch.")
    assert match_application(db, m, "Coinbase") == ml.uid


def test_two_applications_and_no_role_means_unsure(tmp_path):
    a = job(1, "Stripe", "Data Scientist")
    b = job(2, "Stripe", "Backend Engineer")
    db = setup(tmp_path, [a, b], applied=[a, b])
    m = mail("An update on your application", "Unfortunately we won't be moving forward at Stripe.",
             sender="no-reply@stripe.com")
    stats = process_mails(db, [m])
    assert stats["unsure"] == 1 and stats["matched"] == 0
    assert db.status(a.uid) == db.status(b.uid) == "applied"
    assert "2 applications at Stripe" in stats["unsure_mail"][0]["why"]
    # it's listed for her on the dashboard
    from openapply.config import Config
    html = render_html(gather(db, Config({"data_dir": str(tmp_path)})))
    assert "Hiring mail I couldn't place" in html and "An update on your application" in html


def test_only_application_at_a_company_takes_a_mail_that_names_no_role(tmp_path):
    a = job(1, "Discord", "Data Engineer")
    db = setup(tmp_path, [a], applied=[a])
    m = mail("Next step: online assessment", "Please complete the HackerRank assessment within 5 days.",
             sender="talent@discord.com", name="Discord")
    process_mails(db, [m])
    assert db.status(a.uid) == "oa"


def test_a_different_role_at_the_same_company_isnt_forced_in(tmp_path):
    a = job(1, "Discord", "Data Engineer")
    db = setup(tmp_path, [a], applied=[a])
    m = mail("Thank you for applying to Discord",
             "Thanks for applying for the Senior Product Designer role at Discord.", sender="no-reply@discord.com")
    stats = process_mails(db, [m])
    assert stats["unsure"] == 1 and db.status(a.uid) == "applied"


def test_jobs_you_only_found_are_never_marked(tmp_path):
    found = job(1, "Anthropic", "Associate Applied AI, Rotational Program")
    db = setup(tmp_path, [found])
    m = mail("Thank you for applying to Anthropic",
             "Thanks for applying for the Associate Applied AI role at Anthropic.", sender="no-reply@anthropic.com")
    stats = process_mails(db, [m])
    assert db.status(found.uid) == "new"
    assert stats["imported"] == 1  # you applied some other way: added from the mail, not glued to a found job


def test_a_form_the_agent_filled_becomes_applied_on_its_confirmation(tmp_path):
    a = job(1, "Anthropic", "Associate Applied AI, Rotational Program")
    db = setup(tmp_path, [a], filled=[a])
    m = mail("Thank you for applying to Anthropic",
             "Thanks for applying for the Associate Applied AI role at Anthropic.", sender="no-reply@anthropic.com")
    stats = process_mails(db, [m])
    assert db.status(a.uid) == "applied" and stats["changes"][0]["kind"] == "confirmed"


def test_amazon_mail_finds_a_job_listed_under_a_legal_name(tmp_path):
    a = job(1, "ADCI - Karnataka", "Data Scientist II, Risk and Compliance Solutions (RCS)", source="sites",
            url="https://www.amazon.jobs/en/jobs/123")
    b = job(2, "Amazon.com Services LLC", "Data Engineer I, Veritas", source="sites",
            url="https://www.amazon.jobs/en/jobs/456")
    db = setup(tmp_path, [a, b], applied=[a, b])
    m = mail("Your application to Amazon", "Thank you for applying to the Data Scientist II position at Amazon.",
             sender="no-reply@amazon.com", name="Amazon")
    assert match_application(db, m, "Amazon") == a.uid


def test_same_title_twice_is_unsure(tmp_path):
    a = job(1, "Amazon.com Services LLC", "Data Scientist II", source="sites", url="https://www.amazon.jobs/1")
    b = job(2, "Amazon.com Services LLC", "Data Scientist II, Selection Growth Science", source="sites",
            url="https://www.amazon.jobs/2")
    db = setup(tmp_path, [a, b], applied=[a, b])
    m = mail("Interview with Amazon", "We'd like to schedule an interview for the Data Scientist II role.",
             sender="recruiting@amazon.com")
    uid, why = match_application(db, m, "Amazon", explain=True)
    assert uid is None and "2 applications" in why


def test_dry_run_changes_nothing(tmp_path):
    a = job(1, "Discord", "Data Engineer")
    db = setup(tmp_path, [a], applied=[a])
    m = mail("Your application to Discord", "Unfortunately we have decided to move forward with other candidates "
             "for the Data Engineer role.", sender="no-reply@discord.com")
    stats = process_mails(db, [m], dry_run=True)
    assert stats["changes"][0]["kind"] == "rejected" and db.status(a.uid) == "applied"
    assert not db.seen_message(m.message_id)
    process_mails(db, [m])
    assert db.status(a.uid) == "rejected"


def test_track_command_prints_what_it_marked(tmp_path, capsys):
    import yaml
    from openapply.cli import main
    from openapply.config import Config
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"data_dir": str(tmp_path / "data")}))
    db = DB(Config(yaml.safe_load(path.read_text()), path).db_path)
    a = job(1, "Discord", "Data Engineer")
    db.upsert_jobs([a])
    db.set_status(a.uid, "applied")
    eml = tmp_path / "mail"
    eml.mkdir()
    (eml / "1.eml").write_text("From: Discord <talent@discord.com>\nSubject: Interview with Discord\n"
                               "Message-ID: <i1@discord.com>\nDate: Mon, 21 Dec 2026 10:00:00 +0000\n\n"
                               "We'd like to schedule a call about the Data Engineer role.\n")
    main(["--config", str(path), "track", "--from", str(eml), "--dry-run"])
    out = capsys.readouterr().out
    assert "Would mark:" in out and "Discord: Data Engineer: interview" in out and "Nothing was changed" in out
