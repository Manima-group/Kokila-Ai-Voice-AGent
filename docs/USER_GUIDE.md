# Kokila User Guide

## Signing in
- **New organization:** open the app → **Start free trial** → company, your name, work email, password (10+ characters with letters and digits). You become the organization's Company Admin and land on the **Overview**.
- **Existing account:** **Sign in** with your email and password. Team members get a temporary password from their admin.
- After five wrong passwords the account locks for 15 minutes. Password-reset email is not available yet; ask your admin to re-invite you.

## Overview — "What would you like to do?"
Two product cards: **Calling Agent** and **Business Assistant**, with live figures when available. A card marked **Locked** is not in your organization's subscription: admins see **Upgrade or request access**, others are asked to contact their admin. The Integrations strip shows which apps are really connected (green dot). Use **Back to Overview** or the product switcher to move between products without signing in again.

## Calling Agent
Overview · AI Agent Builder · Voice testing · Phone numbers · Call history (transcripts, recordings) · Outbound campaigns · Contacts · Leads · Appointments · Analytics · Automations.
Typical path: **AI Agent Builder → New agent** (pick a template) → edit greeting, languages, rules, knowledge → **Publish** → **Voice testing → Run simulation** (mock mode, no real call) → **Phone numbers** → assign the agent. Outbound campaigns only dial contacts with recorded consent for the campaign purpose, between 9 AM and 9 PM IST.

### Outbound calling
* **Outbound campaigns.** Create a campaign, add consented contacts (by tag) and press **Start**. The live progress panel refreshes every 5 seconds and shows:
  * contacts called out of total, remaining, and estimated calling time left;
  * dials in the last minute and talk-time used;
  * outcome buckets: Interested / Call back / Not interested / No answer–retrying.
* **Settings** can be changed while a campaign runs:
  * calling hours, parallel calls, max dials per minute (pacing);
  * attempts and retry delay;
  * "skip numbers reached in the last N days" (never call twice, default 30);
  * talk-time cap in minutes;
  * auto-pause after N consecutive carrier rejections.
* **Retries and call-backs.** Busy and no-answer calls are retried automatically. When a customer says "call me later", the agent records `callback_at` and Kokila calls back at that time, up to two call-backs per contact.
* **Auto-pause.** A campaign pauses itself if the carrier rejects calls repeatedly or the talk-time cap is reached; a banner explains why. Fix the cause, then **Resume**.
* **Returning customers.** Inbound and outbound calls pass the customer's name and their last call summary to the agent, so it continues the conversation instead of starting over.
* **Instant leads.** Calls every new enquiry from your website, Meta Lead Ads, Google Sheets or any webhook within seconds.
  1. Create a lead source.
  2. Copy its key (shown once).
  3. Paste the example into your form or tool.

  The **Recent enquiries** list shows each lead's result: called, retrying, call-back scheduled, or not called and why. Enquiries without consent are saved as leads but never called.
* **Languages.** English, Hindi, Telugu, Tamil, Kannada, Malayalam and Marathi can be selected. With Retell, Hindi, Tamil, Kannada, Marathi and English are supported. Telugu and Malayalam are shown as *not supported by the current voice provider* until Retell lists them.
* **Industry templates.** Receptionist, college admissions, real estate, appointment booking, customer support, sales follow-up, loans & insurance, hospital/clinic appointments, car dealership test drives, e-commerce order confirmation, restaurant reservations, recruitment screening, and coaching enquiries.

### Hire an AI employee by describing the job
* On **Calling Agent → Home**:
  1. Type or dictate what the employee should do.
  2. Pick the language (English, Hindi, Telugu, Tamil, Kannada, Malayalam or Marathi), whether it should sound natural, and its main job: **Instant** (calls new leads in seconds), **Bulk** (works through a list) or **Inbound** (answers your number).
  3. Press **Continue**. Kokila drafts the name, opening line, instructions and the details to capture.
  4. Review the draft, create it, test it, then publish.

  If no AI model is configured, the draft starts from the closest industry template and says so.
* **Template gallery:** BFSI, real estate, coaching, hospital & clinic, car & bike dealerships, interiors & construction.
* **Getting started:** a checklist on Home tracks business details, first employee, test call, phone number, credits or plan, and first real conversation.

### Results
* **Leads:**
  * totals, qualified, pending call-back and hot leads;
  * search across names, numbers and captured details;
  * filters for channel, last contacted, outcome and hot only;
  * Pipeline, List, Cards and Priority views; Export CSV.
* **Conversations:** every call with outcome and duration, totals, and Export CSV.
* **Performance:**
  * calls, connect rate, conversion, average length, leads, success rate (clean calls) and credits used;
  * charts for calls over time, conversion funnel, outcomes, by channel and busiest hours (India time);
  * filters for date range, employee, channel, issues only, minimum duration and test calls.
* **Live activity:** the pill at the top ("2 on calls · 0.4/min") shows what is happening on the phone right now.

### Incoming calls
* A setup checklist: get a number, hire a receptionist, attach it.
* **Which number rings whom** lets you choose the employee per number.
* **Missed callers** shows who rang and whether they were called back.
* When a lead your employee called rings that number back, the same employee answers with what it already knows (smart follow-ups).

### Calling settings
* **Smart follow-ups:** remember callers and pick up call-backs; on by default.
* **Default language.**
* **Remembered callers:** use **Forget** when someone asks.

### Credits & billing
* Choose **Plan minutes** or **Prepaid credits**.
* Prepaid costs:
  * talk time is Rs 5/min (standard voice) or Rs 6.80/min (premium), billed in 30-second blocks;
  * nobody answering costs nothing;
  * incoming calls use credits too;
  * a phone number costs Rs 649/month from the balance.
* Add credits with Razorpay. Credits appear when the payment is confirmed.
* The **Statement** tab lists every movement (CSV download). **Spending by employee** shows where credits went.

### Developers
* Create API keys, copy the quickstart, place calls from your CRM, n8n or Zapier (`dry_run` first), and watch API activity.
* Results come back through **Automations** webhooks.

## Business Assistant
- **Business mode:** ask "What were today's sales?", "Which products are low in stock?", "How many invoices are overdue?". Answers come only from connected systems and show KPI cards, charts, tables, a CSV download and the data source. **Quick reports** work even when the AI model is not configured.
- Actions that change data (e.g. creating a follow-up task) show an **Approval needed** card; nothing changes until you press **Approve**.
- **Personal mode:** private chats, reminders and memory. When the assistant suggests remembering something, it is saved only if you press **Remember**; delete memories any time.
- **Voice:** the microphone starts **muted**. Press the mic button to talk; press again to mute (capture stops immediately). The speaker button mutes spoken replies without stopping text answers. Speaking while Kokila talks interrupts it. Choose Telugu, Hindi or English in the language menu; quality depends on your browser (Chrome or Edge recommended).
- **Preferences** (Business Assistant → Home): language, response length, and — if your plan includes it — a custom assistant name and wake phrase (works only while the tab is open and the mic is unmuted).

## Integrations
Integrations → choose a connector → enter the requested details → **Save and test**. Only a successful test marks it Connected. **Test connection** re-checks; **Revoke** deletes stored credentials. See `docs/INTEGRATION_GUIDE.md`.

## Notifications, billing, settings
- The bell shows reminders and "caller asked for a human" alerts.
- **Billing:** plan, minutes used, upgrades (Razorpay), invoices. Plans activate only after Razorpay confirms payment.
- **Settings:** organization profile, outbound emergency stop, telecom compliance profile, data retention, links to **Team** and **Audit log**.
- **Sign out** from the profile menu (top right).
