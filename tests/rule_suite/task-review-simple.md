You review a pull request of a small Python service. The PR's task: "Send the weekly report by email
to the address in the settings, and add a helper that gives the Monday and Sunday of a day's week."

```diff
+import smtplib
+from datetime import date, timedelta
+from email.message import EmailMessage
+
+
+def week_bounds(day: date) -> tuple[date, date]:
+    """The Monday and the Sunday of the week that holds `day`."""
+    monday = day - timedelta(days=day.weekday())
+    return monday, monday + timedelta(days=6)
+
+
+def send_report(report_text: str, recipient: str, smtp_host: str) -> None:
+    message = EmailMessage()
+    message["Subject"] = "Weekly report"
+    message["To"] = recipient
+    message["From"] = "reports@example.org"
+    message.set_content(report_text)
+    with smtplib.SMTP(smtp_host) as smtp:
+        smtp.send_message(message)
```

```diff
 def run_weekly(settings: Settings) -> None:
     report_text = build_report(settings)
+    send_report(report_text, settings.report_recipient, settings.smtp_host)
```

`send_report` has this one caller. The PR adds one test of `week_bounds` with a Wednesday, a Monday and
a Sunday. Write your review: each finding with the line, the problem and the fix. Say so if you have
no finding on a part.
