#!/usr/bin/env python3
"""
Bulk outreach sender — resumable, daily-capped, rate-limited.

Design goals:
  - Never re-send to someone already emailed (state tracked in sent_log.csv)
  - Stop after MAX_PER_RUN sends so a GitHub Actions cron job can run this
    once a day and gradually work through the list instead of blasting
    everything at once (which is the #1 reason accounts get spam-flagged)
  - 45s delay between sends (configurable)
  - Basic bounce/error handling — failures are logged, not retried forever
  - Every environment value below should be set as a GitHub Actions Secret,
    exactly like your existing email-agent repo does.

Required environment variables:
  SMTP_HOST        e.g. smtp.zoho.com
  SMTP_PORT        e.g. 465
  SMTP_USER        your sending email address
  SMTP_APP_PASSWORD  Zoho app-specific password
  FROM_NAME        display name shown to recipients
  REPLY_TO         reply-to address (can be same as SMTP_USER)
  PHYSICAL_ADDRESS  a real mailing address (CAN-SPAM requires this for
                    commercial email)
  UNSUBSCRIBE_EMAIL  address recipients can reply to, to opt out

Optional:
  MAX_PER_RUN       default 400 (stay comfortably under provider daily caps)
  DELAY_SECONDS     default 45
  RECIPIENTS_FILE   default recipients.csv
  SENT_LOG_FILE     default sent_log.csv
  SUBJECT_FILE      default subject.txt
  BODY_FILE         default body.txt
"""

import csv
import os
import smtplib
import ssl
import sys
import time
from datetime import datetime, timezone
from email.mime.text import MIMEText
from email.utils import formataddr

def env(name, default=None, required=False):
    val = os.environ.get(name, default)
    if required and not val:
        print(f"ERROR: missing required environment variable {name}", file=sys.stderr)
        sys.exit(1)
    return val

SMTP_HOST = env("SMTP_HOST", required=True)
SMTP_PORT = int(env("SMTP_PORT", "465"))
SMTP_USER = env("SMTP_USER", required=True)
SMTP_PASS = env("SMTP_APP_PASSWORD", required=True)
FROM_NAME = env("FROM_NAME", required=True)
REPLY_TO = env("REPLY_TO", SMTP_USER)
PHYSICAL_ADDRESS = env("PHYSICAL_ADDRESS", required=True)
UNSUBSCRIBE_EMAIL = env("UNSUBSCRIBE_EMAIL", SMTP_USER)
CC_ADDRESSES = ["tarun@adeptscripts.com", "anudeep@adeptscripts.com"]

MAX_PER_RUN = int(env("MAX_PER_RUN", "400"))
DELAY_SECONDS = int(env("DELAY_SECONDS", "45"))
RECIPIENTS_FILE = env("RECIPIENTS_FILE", "recipients.csv")
SENT_LOG_FILE = env("SENT_LOG_FILE", "sent_log.csv")
SUBJECT_FILE = env("SUBJECT_FILE", "subject.txt")
BODY_FILE = env("BODY_FILE", "body.txt")


def load_recipients(path):
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        return [row["email"].strip() for row in reader if row.get("email", "").strip()]


def load_sent(path):
    if not os.path.exists(path):
        return set()
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        return {row["email"].strip().lower() for row in reader}


def append_sent_log(path, email, status, detail=""):
    file_exists = os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if not file_exists:
            writer.writerow(["email", "status", "timestamp_utc", "detail"])
        writer.writerow([email, status, datetime.now(timezone.utc).isoformat(), detail])


def build_message(to_addr, subject, body_template):
    body = body_template.replace("{{unsubscribe_email}}", UNSUBSCRIBE_EMAIL)
    footer = (
        f"\n\n---\n{PHYSICAL_ADDRESS}\n"
        f"If you'd rather not receive future emails like this, just reply to "
        f"{UNSUBSCRIBE_EMAIL} with 'unsubscribe' and you'll be removed."
    )
    full_body = body + footer

    msg = MIMEText(full_body, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = formataddr((FROM_NAME, SMTP_USER))
    msg["To"] = to_addr
    if CC_ADDRESSES:
        msg["Cc"] = ", ".join(CC_ADDRESSES)
    msg["Reply-To"] = REPLY_TO
    return msg


def main():
    recipients = load_recipients(RECIPIENTS_FILE)
    already_sent = load_sent(SENT_LOG_FILE)

    with open(SUBJECT_FILE, encoding="utf-8") as f:
        subject = f.read().strip()
    with open(BODY_FILE, encoding="utf-8") as f:
        body_template = f.read()

    pending = [e for e in recipients if e.lower() not in already_sent]
    print(f"Total recipients: {len(recipients)} | already sent: {len(already_sent)} | "
          f"pending: {len(pending)}")

    if not pending:
        print("Nothing left to send. Done.")
        return

    batch = pending[:MAX_PER_RUN]
    print(f"Sending this run: {len(batch)} (cap = {MAX_PER_RUN})")

    context = ssl.create_default_context()
    sent_count = 0
    fail_count = 0

    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=context) as server:
        server.login(SMTP_USER, SMTP_PASS)

        for i, addr in enumerate(batch, 1):
            msg = build_message(addr, subject, body_template)
            envelope_recipients = [addr] + CC_ADDRESSES
            try:
                server.sendmail(SMTP_USER, envelope_recipients, msg.as_string())
                append_sent_log(SENT_LOG_FILE, addr, "sent")
                sent_count += 1
                print(f"[{i}/{len(batch)}] sent -> {addr}")
            except smtplib.SMTPException as e:
                append_sent_log(SENT_LOG_FILE, addr, "failed", str(e))
                fail_count += 1
                print(f"[{i}/{len(batch)}] FAILED -> {addr}: {e}")

            if i < len(batch):
                time.sleep(DELAY_SECONDS)

    remaining = len(pending) - sent_count
    print(f"\nRun complete. Sent: {sent_count}  Failed: {fail_count}  "
          f"Remaining after this run: {remaining}")
    if remaining > 0:
        days_left = -(-remaining // MAX_PER_RUN)  # ceil
        print(f"At {MAX_PER_RUN}/run, ~{days_left} more scheduled run(s) needed.")


if __name__ == "__main__":
    main()
