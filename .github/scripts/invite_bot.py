#!/usr/bin/env python3
"""freedns.my - the invitation bot that runs on GitHub Actions.

It reads the issue form, checks it against the rules below, labels the issue, and - only when every check
passes - asks freedns.my for a single-use code. The code itself is mailed to the requestor by the site, so
it never appears in the issue, in a comment or in this log.

Rules
  * the GitHub handle in the form must equal the account that opened the issue
  * that account must be at least MIN_ACCOUNT_DAYS old
  * the address must be a mainstream mailbox; domains of our own (@freedns.my) are allowed too
  * temp-mail domains are refused outright
  * the purpose must be long enough, free of filler, and mention something concrete
  * both consent boxes are required
Anything that is merely unclear (a very short but real-sounding purpose) becomes "needs-review" instead of
"issue-error", so a human decides rather than the bot rejecting it.

A maintainer can put a bypass label on an issue ("Pass tomorrow", or just "pass") to wave it through: every
check is skipped and the code is still created and mailed. Run the workflow by hand with the sweep input to
apply that to issues that carried the label before the bot existed.

Every verdict comment carries a fingerprint of the text it judged. Editing the form changes that fingerprint,
so a corrected request is checked again; the bot may edit its own labels without re-triggering itself.
"""

import hashlib
import hmac
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

API = "https://api.github.com"
REPO = os.environ.get("GITHUB_REPOSITORY", "")
TOKEN = os.environ.get("GITHUB_TOKEN", "")
EVENT = os.environ.get("GITHUB_EVENT_PATH", "")
BOT_SECRET = os.environ.get("FREEDNS_BOT_SECRET", "")
BOT_ENDPOINT = os.environ.get("FREEDNS_BOT_ENDPOINT", "https://freedns.my/api/invite-bot.php")

LABEL_OK = "issue-approved"
LABEL_BAD = "issue-error"
LABEL_HUMAN = "needs-review"

MIN_ACCOUNT_DAYS = 30
MIN_PURPOSE_CHARS = 30
MAX_PURPOSE_CHARS = 1200

# Mainstream mailboxes only. Custom domains are refused on purpose - a domain that does not exist yet is a
# classic way to get a code that cannot be traced back to anybody.
ALLOWED_DOMAINS = {
    # international
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "live.cn", "msn.com",
    "icloud.com", "me.com", "mac.com", "yahoo.com", "yahoo.co.jp", "ymail.com",
    "proton.me", "protonmail.com", "pm.me", "gmx.com", "gmx.net", "mail.com", "zoho.com",
    "fastmail.com", "aol.com", "tutanota.com", "tuta.io",
    # China
    "qq.com", "foxmail.com", "163.com", "126.com", "yeah.net", "sina.com", "sina.cn",
    "sohu.com", "139.com", "189.cn", "aliyun.com", "chinaren.com", "vip.163.com", "vip.qq.com",
    # our own service
    "freedns.my",
}

TEMP_DOMAIN_PATTERNS = [
    r"mailinator\.", r"guerrillamail\.", r"10minutemail\.", r"temp-?mail", r"yopmail\.",
    r"trashmail\.", r"sharklasers\.", r"getnada\.", r"dispostable\.", r"throwawaymail\.",
    r"dropmail\.", r"mailnesia\.", r"maildrop\.", r"tempmail", r"fakeinbox", r"mytemp\.email",
    r"spam4\.me", r"tempail\.", r"mohmal\.", r"emailondeck\.", r"burnermail\.", r"tempr\.email",
    r"moakt\.", r"inboxkitten\.", r"1secmail\.", r"www\.?temp", r"linshiyouxiang", r"24mail\.",
]

FILLER = re.compile(r"^(?:a|an|the|test|testing|asdf+|qwer+|123+|abc+|none|n/?a|no|nothing|why|idk|"
                    r"哈哈+|测试+|随便+|无|没有|没什么|随便写写|凑字数)[\s.!。！?？]*$", re.I)

PURPOSE_HINTS = [
    "blog", "site", "website", "homepage", "server", "vps", "nas", "home lab", "homelab", "docker",
    "record", "dns", "subdomain", "domain", "project", "portfolio", "learn", "study",
    "test", "demo", "api", "panel", "monitor", "uptime", "blogging", "docs", "wiki", "nextcloud",
    "博客", "个人网站", "网站", "站点", "服务器", "家庭", "内网", "解析", "记录", "子域", "域名",
    "项目", "学习", "测试", "演示", "接口", "面板", "监控", "备份", "导航", "图床", "建站",
]

BOT_MARKER_PREFIX = "<!-- freedns-invite-bot sha="
BOT_MARKER = BOT_MARKER_PREFIX + "-->"

# A maintainer can wave a request through by putting one of these labels on it: the checks are skipped, the
# code is still created and mailed. Case, spaces, dashes and underscores do not matter.
BYPASS_LABELS = {"pass", "passed", "pass tomorrow", "pass-tomorrow", "pass_to_tomorrow"}


def api(method: str, path: str, payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(API + path, data=data, method=method)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    req.add_header("User-Agent", "freedns-invite-bot")
    if TOKEN:
        req.add_header("Authorization", "Bearer " + TOKEN)
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            body = resp.read().decode("utf-8", "replace")
            return resp.status, (json.loads(body) if body.strip().startswith(("{", "[")) else body)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        print("API %s %s -> %s %s" % (method, path, exc.code, body[:300]))
        return exc.code, body
    except Exception as exc:  # noqa: BLE001
        print("API %s %s failed: %r" % (method, path, exc))
        return 0, ""


def section(body: str, heading_patterns) -> str:
    """Return the text of a form section, given one or more alternative heading patterns."""
    lines = body.splitlines()
    for idx, line in enumerate(lines):
        if any(re.search(p, line, re.I) for p in heading_patterns):
            out = []
            for follow in lines[idx + 1:]:
                if follow.startswith("###"):
                    break
                out.append(follow)
            return "\n".join(out).strip()
    return ""


def normalise_email(value: str) -> str:
    value = value.strip().strip("<>").strip()
    match = re.search(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", value)
    return match.group(0).lower() if match else ""


def email_problem(email: str):
    if not email:
        return "no e-mail address was found in the form"
    domain = email.rsplit("@", 1)[-1]
    if any(re.search(p, domain.strip(), re.I) for p in TEMP_DOMAIN_PATTERNS):
        return "that is a temporary mailbox"
    if domain not in ALLOWED_DOMAINS:
        return "the address must be a mainstream mailbox, or @freedns.my (custom domains are not accepted)"
    return None


def purpose_problem(purpose: str):
    text = re.sub(r"\s+", " ", purpose).strip()
    if len(text) < 8:
        return "error", "the purpose is empty"
    if FILLER.match(text):
        return "error", "the purpose is filler, not a description"
    if len(text) < MIN_PURPOSE_CHARS:
        return "review", "the purpose is too short to judge"
    if len(text) > MAX_PURPOSE_CHARS:
        return "error", "the purpose is unreadably long"
    if not any(h in text.lower() for h in PURPOSE_HINTS):
        return "review", "the purpose does not mention anything the registry can recognise"
    return None, ""


def body_hash(body: str) -> str:
    """A short fingerprint of the form text: an edit changes it, a label does not."""
    return hashlib.sha256((body or "").encode("utf-8")).hexdigest()[:12]


def last_checked_hash(number: int) -> str:
    """The fingerprint stored in the newest verdict comment, or "" when there is none yet."""
    for comment in api("GET", "/repos/%s/issues/%s/comments?per_page=100" % (REPO, number))[1] or []:
        text = comment.get("body") or ""
        if "freedns-invite-bot" not in text:
            continue
        match = re.search(r"freedns-invite-bot sha=([0-9a-f]{6,40})", text)
        if match:
            return match.group(1)
        return "old"   # a comment from before the hash existed
    return ""


def load_event_issue():
    """The issue of the event that started the run, or None when this is not an issue event."""
    if not EVENT or not os.path.exists(EVENT):
        return None
    with open(EVENT, encoding="utf-8") as fh:
        event = json.load(fh)

    return event.get("issue") or None


def list_bypass_issues():
    """Every open issue that carries a bypass label - used by the manual sweep."""
    out = []
    page = 1
    while page <= 10:
        status, batch = api("GET", "/repos/%s/issues?state=open&per_page=100&page=%d" % (REPO, page))
        if status != 200 or not isinstance(batch, list):
            break
        for item in batch:
            if item.get("pull_request"):
                continue
            names = {(l.get("name") or "").strip().lower().replace("_", " ").replace("-", " ")
                     for l in (item.get("labels") or [])}
            if names & {b.replace("-", " ").replace("_", " ") for b in BYPASS_LABELS}:
                out.append(item)
        if len(batch) < 100:
            break
        page += 1
    return out


def process_issue(issue, force: bool = False) -> int:
    number = int(issue.get("number") or 0)
    body = issue.get("body") or ""
    author = (issue.get("user") or {}).get("login", "")
    if number <= 0 or not author:
        print("not an issue event")
        return 0

    print("issue #%s by %s" % (number, author))

    labels = {(l.get("name") or "").strip().lower().replace("_", " ").replace("-", " ")
              for l in (issue.get("labels") or [])}
    bypass = bool(labels & {b.replace("-", " ").replace("_", " ") for b in BYPASS_LABELS})
    print("labels: %s%s" % (", ".join(sorted(labels)) or "(none)", "  <-- PASS TOMORROW" if bypass else ""))

    # "Already checked" now means "checked for this exact text". Editing the form changes the hash, so a
    # corrected request is checked again instead of being ignored; a label change does not, so the bot cannot
    # start a loop with itself by editing its own labels.
    fingerprint = body_hash(body)
    previous = last_checked_hash(number)
    print("text hash: %s (last verdict: %s)%s" % (fingerprint, previous or "none", "  forced" if force else ""))

    if not force and not bypass and previous == fingerprint:
        if LABEL_OK.lower() in labels:
            print("already approved for this text; nothing to do")
        else:
            print("this exact text was already checked; waiting for an edit")
        return 0

    problems = []       # hard errors -> issue-error
    questions = []      # unclear -> needs-review
    facts = []

    # ---- 1. the handle in the form must be the account that opened the issue
    typed = section(body, [r"github\s*handle", r"github\s*用户名"])
    typed_handle = typed.strip().lstrip("@").split()[0] if typed.strip() else ""
    if not typed_handle:
        problems.append("the GitHub handle field is empty")
    elif typed_handle.lower() != author.lower():
        problems.append("the handle in the form (%s) is not the account that opened the issue (%s)"
                        % (typed_handle, author))
    facts.append("handle: %s" % author)

    # ---- 2. the account must not be brand new
    status, user = api("GET", "/users/%s" % author)
    if status == 200 and isinstance(user, dict):
        created = user.get("created_at", "")
        if created:
            try:
                age_days = (datetime.now(timezone.utc) - datetime.strptime(
                    created, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)).days
            except ValueError:
                age_days = None
            if age_days is not None:
                facts.append("account age: %d days" % age_days)
                if age_days < MIN_ACCOUNT_DAYS:
                    problems.append("the GitHub account is only %d days old (minimum %d)"
                                    % (age_days, MIN_ACCOUNT_DAYS))
        if user.get("suspended_at"):
            problems.append("the GitHub account is suspended")

    # ---- 3. the e-mail address
    email = normalise_email(section(body, [r"e-?mail address", r"电子邮箱", r"邮箱"]))
    problem = email_problem(email)
    if problem:
        problems.append(problem)
    facts.append("address: %s" % (email or "(missing)"))

    # ---- 4. the purpose
    purpose = section(body, [r"what do you want", r"用途", r"申请理由"])
    kind, why = purpose_problem(purpose)
    if kind == "error":
        problems.append(why)
    elif kind == "review":
        questions.append(why)

    # ---- 5. the two consent boxes
    lower = body.lower()
    if "i have read and accept the terms" not in lower or "i agree that the e-mail address" not in lower:
        # the rendered body carries "- [X]" markers only for checked boxes
        checked = len(re.findall(r"-\s*\[[xX]\]", body))
        if checked < 2:
            problems.append("the terms / privacy boxes are not both ticked")

    # ---- decide
    if bypass:
        # A maintainer waved it through: keep whatever the checks said in the log, but approve anyway. The
        # address is still required - there is nowhere to send the code without it.
        if problems:
            print("bypass label: ignoring", problems)
        if not email:
            problems = ["the e-mail address is missing, so there is nowhere to send the code"]
            questions = []
        else:
            problems = []
            questions = []

    if problems:
        label, title = LABEL_BAD, "The request needs fixing"
        text = (BOT_MARKER_PREFIX + fingerprint + " -->\n" + "### This request cannot be accepted yet\n\n"
                + "\n".join("- " + p for p in problems)
                + "\n\nPlease edit the issue above (the pencil icon) and fix the points listed; "
                  "the check runs again on the edit.\n")
        print("rejected:", problems)
    elif questions:
        label, title = LABEL_HUMAN, "Waiting for a human"
        text = (BOT_MARKER_PREFIX + fingerprint + " -->\n" + "### A human will look at this one\n\n"
                + "\n".join("- " + q for q in questions)
                + "\n\nThe automated checks passed, but the purpose is too thin to approve automatically. "
                  "No action is needed from you right now.\n")
        print("human review:", questions)
    else:
        label, title = LABEL_OK, "Approved"
        result = call_registry(issue, author, email, purpose)
        if result.get("issued"):
            text = (BOT_MARKER_PREFIX + fingerprint + " -->\n" + "### Approved"
                    + (" (maintainer override)" if bypass else "") + "\n\n"
                    + "A single-use invitation code was mailed to `" + email + "`.\n\n"
                    + "Use it at https://freedns.my/account/register.php - it works once, so do not post it "
                      "anywhere. If the message does not arrive within a few minutes, check the spam folder, "
                      "then reply here.\n")
            print("issued", result.get("masked"))
        elif result.get("ok"):
            text = (BOT_MARKER_PREFIX + fingerprint + " -->\n" + "### Approved\n\n"
                    + "The checks passed, but no new code was created: "
                    + (result.get("reason") or "one was already sent to this address") + ".\n")
            print("approved, no new code:", result.get("reason"))
        else:
            label, title = LABEL_HUMAN, "Approved - code not sent"
            text = (BOT_MARKER_PREFIX + fingerprint + " -->\n" + "### Checks passed, the code could not be sent\n\n"
                    + "`" + str(result.get("error") or "unknown error") + "`\n\n"
                      "A human will sort this out and mail the code by hand.\n")
            print("registry call failed:", result)

    # labels (create them when the repository has none yet)
    api("POST", "/repos/%s/issues/%s/labels" % (REPO, number), {"labels": [label]})
    for other in (LABEL_BAD, LABEL_HUMAN, LABEL_OK):
        if other != label:
            api("DELETE", "/repos/%s/issues/%s/labels/%s" % (REPO, number, urllib.parse.quote(other)))

    api("POST", "/repos/%s/issues/%s/comments" % (REPO, number), {"body": text})
    api("PATCH", "/repos/%s/issues/%s" % (REPO, number), {"title": "[invite] " + title + " - " + author})
    return 0


def call_registry(issue, author, email, purpose):
    if not BOT_SECRET:
        return {"ok": False, "error": "FREEDNS_BOT_SECRET is not set in the repository secrets"}
    payload = json.dumps({
        "issue": int(issue.get("number") or 0),
        "handle": author,
        "email": email,
        "purpose": purpose[:500],
    }).encode()
    signature = "sha256=" + hmac.new(BOT_SECRET.encode(), payload, hashlib.sha256).hexdigest()
    req = urllib.request.Request(BOT_ENDPOINT, data=payload, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Hub-Signature-256", signature)
    req.add_header("User-Agent", "freedns-invite-bot")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        print("registry HTTP", exc.code, detail[:300])
        return {"ok": False, "error": "registry answered HTTP %s" % exc.code}
    except Exception as exc:  # noqa: BLE001
        print("registry call failed: %r" % exc)
        return {"ok": False, "error": "registry unreachable"}


def main() -> int:
    if "--sweep" in sys.argv[1:]:
        issues = list_bypass_issues()
        print("sweep: %d issue(s) with a bypass label" % len(issues))
        for item in issues:
            try:
                process_issue(item, force=True)
            except SystemExit:
                raise
            except Exception as exc:  # noqa: BLE001
                print("issue #%s failed: %r" % (item.get("number"), exc))
        return 0

    issue = load_event_issue()
    if issue is None:
        print("no event payload")
        return 0

    # A label change does not alter the text, so it is only worth acting on when the label is the bypass
    # one - that is the operator asking for a decision either way.
    action = ""
    changed = ""
    if EVENT and os.path.exists(EVENT):
        with open(EVENT, encoding="utf-8") as fh:
            action = str(json.load(fh).get("action") or "")
        changed = str(issue.get("label", {}).get("name") if isinstance(issue.get("label"), dict) else "").strip().lower()
    force = bool(
        (action in ("labeled", "unlabeled")
         and changed.replace("-", " ").replace("_", " ") in
         {b.replace("-", " ").replace("_", " ") for b in BYPASS_LABELS})
    )
    print("event: %s%s" % (action or "?", " on label '" + changed + "'" if changed else ""))
    return process_issue(issue, force=force)


if __name__ == "__main__":
    sys.exit(main())
