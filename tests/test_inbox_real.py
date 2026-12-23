"""Inbox status on real-world mail: the employer, never the sending service; a role only when named."""

import pytest

from openapply.db import DB
from openapply.tracker import Mail, guess_company, guess_role, is_platform, process_mails


def mail(subject, body="", sender="no-reply@myworkday.com", name="Workday", n=[0]):
    n[0] += 1
    return Mail(f"<m{n[0]}@x>", "2026-12-22T10:00:00+00:00", name, sender, subject, body)


# Subject lines from a real inbox (Dec 2026), with the sender kinds they came from.
REAL = [
    (mail("Important information about your application to Pallet", sender="no-reply@ashbyhq.com", name="No Reply"),
     "Pallet", None),
    (mail("Your Application at ZoomInfo", "Thank you for your interest in the Research Analyst I position at ZoomInfo.",
          sender="no-reply@zoominfo.com", name="No Reply"), "ZoomInfo", "Research Analyst I"),
    (mail("Your Application with IG | tasty", "Thank you for applying to the Junior Software Engineer role.",
          sender="noreply@applicantemails.com", name="Applicantemails"), "IG", "Junior Software Engineer"),
    (mail("Your candidate reference number - UBS.", "Thank you for your application. Please keep the following "
          "number.", sender="noreply@portal.example.com", name="Portal"), "UBS", None),
    (mail("Update from Highmark Health about your Job Application for\n Associate",
          "The competition is exceptionally strong for this position.", sender="highmark@myworkday.com"),
     "Highmark Health", None),
    (mail("Your Application for Sofware Engineer- Early Career (Platform) at Nomi Health",
          sender="no-reply@greenhouse.io", name="No Reply"), "Nomi Health", "Sofware Engineer- Early Career (Platform)"),
    (mail("Engineering Manager, UX AI Enablement | Your application to Etsy", sender="no-reply@greenhouse.io"),
     "Etsy", "Engineering Manager, UX AI Enablement"),
    (mail("Thank you for your interest in Associate Software Engineer at Ascend Learning",
          "We have reviewed the requirements of the role.", sender="no-reply@icims.com", name="No Reply"),
     "Ascend Learning", "Associate Software Engineer"),
    (mail("Thank you for applying", "Thank you for applying to the Software Engineer I, AI position at BDO. "
          "Best of luck in your search.", sender="bdo@myworkday.com"), "BDO", "Software Engineer I, AI"),
    (mail("Thank you for applying", "Best of luck in your job search.", sender="donotreply@ccsend.com",
          name="Ccsend"), None, None),
    (mail("Your application", "We received it.", sender="careers-inbox@recruitee.com", name="Recruitee-inbox"),
     None, None),
]


@pytest.mark.parametrize("m,company,role", REAL, ids=[r[0].subject[:40] for r in REAL])
def test_real_subjects(m, company, role):
    assert guess_company(m) == company
    assert guess_role(m) == role


def test_sending_services_are_never_employers():
    for name in ("Workday", "No Reply", "Ccsend", "Applicantemails", "Recruitee-inbox", "Portal", "noreply",
                 "Greenhouse", "myworkday", "Talent Acquisition"):
        assert is_platform(name), name
    for name in ("BDO", "Etsy", "ZoomInfo", "Highmark Health", "IG", "UBS", "Honeyhomes"):
        assert not is_platform(name), name


def test_different_workday_employers_stay_apart(tmp_path):
    db = DB(tmp_path / "t.db")
    a = mail("Thank you for applying", "Thank you for applying to the Software Engineer I, AI position at BDO.",
             sender="bdo@myworkday.com")
    b = mail("Update from Highmark Health about your Job Application for Associate",
             "Unfortunately we have decided to move forward with other candidates.", sender="hh@myworkday.com")
    c = mail("Thank you for applying", "Thank you for applying. We'll be in touch.", sender="x@myworkday.com")
    stats = process_mails(db, [a, b, c])
    rows = {r["company"]: (r["title"], r["status"]) for r in db.conn.execute(
        "SELECT j.company, j.title, a.status FROM jobs j JOIN applications a ON a.uid=j.uid")}
    assert rows == {"BDO": ("Software Engineer I, AI", "applied"),
                    "Highmark Health": ("(role not named in the mail)", "rejected")}
    assert stats["unmatched"] == 1  # no employer in it: nothing is made up


def test_a_later_mail_names_the_role(tmp_path):
    db = DB(tmp_path / "t.db")
    first = mail("Your application to Pallet", "Thanks, we got it.", sender="no-reply@ashbyhq.com", name="No Reply")
    later = mail("Interview with Pallet", "We'd like to schedule a call about the Data Engineer role.",
                 sender="no-reply@ashbyhq.com", name="No Reply")
    process_mails(db, [first])
    process_mails(db, [later])
    row = db.conn.execute("SELECT j.title, a.status FROM jobs j JOIN applications a ON a.uid=j.uid").fetchone()
    assert (row["title"], row["status"]) == ("Data Engineer", "interview")


def test_start_over_undoes_earlier_runs_only_where_mail_decided(tmp_path, capsys):
    import yaml
    from openapply.cli import main
    from openapply.config import Config
    from openapply.models import Job
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"data_dir": str(tmp_path / "data")}))
    db = DB(Config(yaml.safe_load(path.read_text()), path).db_path)
    junk = Job(source="email", source_id="j1", company="Workday", title="applying to the Software Engineer", url="")
    adobe = Job(source="sites", source_id="a1", company="Adobe", title="2027 Intern- Software Engineer", url="u1")
    filled = Job(source="ashby", source_id="o1", company="OpenAI", title="Data Scientist", url="u2")
    mine = Job(source="greenhouse", source_id="s1", company="Stripe", title="Data Scientist", url="u3")
    db.upsert_jobs([junk, adobe, filled, mine])
    t = "2026-12-21T10:00:00+00:00"
    for j, kind, mid in ((junk, "applied", "<1>"), (adobe, "rejected", "<2>"), (filled, "applied", "<3>"),
                         (mine, "applied", "<4>")):
        db.add_event(j.uid, kind, at=t, sender="x@y.com", message_id=mid)
        db.set_status(j.uid, "rejected" if kind == "rejected" else "applied", at=t)  # what an old run did
    db.add_event(filled.uid, "agent", detail="ready")
    db.set_status(mine.uid, "applied", note="set by hand", force=True)  # she marked it herself later
    db.add_event(None, "rejected", at=t, sender="z@y.com", message_id="<5>", detail="unsure: two")

    main(["--config", str(path), "track", "--start-over"])
    out = capsys.readouterr().out
    assert "Would remove 1" in out and "Workday" in out and "Adobe" in out and "Nothing was changed" in out
    assert db.status(adobe.uid) == "rejected" and db.get_job(junk.uid)

    main(["--config", str(path), "track", "--start-over", "--yes"])
    db = DB(Config(yaml.safe_load(path.read_text()), path).db_path)
    assert db.get_job(junk.uid) is None
    assert db.status(adobe.uid) == "new"  # only a mail ever said otherwise
    assert db.status(filled.uid) == "applied" and db.status(mine.uid) == "applied"
    assert not any(db.seen_message(m) for m in ("<1>", "<2>", "<3>", "<4>", "<5>"))  # read again next time
    assert list((tmp_path / "data").glob("openapply-*.db.bak"))
