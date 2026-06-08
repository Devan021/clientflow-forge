# Technical Requirements Document

## Client

Northstar Dental Clinics

## Project

AI-Assisted Lead Intake, Triage, CRM Update, and Sales Alert Workflow

## Background

Northstar Dental Clinics receives new patient inquiries from its website contact form, Meta lead ads, and occasional manually entered referral leads. The operations team currently checks email, copies lead details into HubSpot, updates a Google Sheet, and sends Slack alerts to the front desk when a lead looks urgent. This manual process is slow and inconsistent.

The client wants an n8n automation draft that can be reviewed and tested before production activation.

## Business Goal

Create an inactive n8n workflow draft that accepts a new lead, normalizes the data, classifies urgency and sales priority, prepares CRM and reporting payloads, and alerts the right internal team when follow-up should happen quickly.

## Required Workflow Summary

The workflow should:

1. Start with a Manual Trigger for safe testing.
2. Include notes for replacing the Manual Trigger with a Webhook later.
3. Normalize lead fields from website forms, Meta ads, or manual referral input.
4. Score the lead as `high`, `medium`, or `low` priority.
5. Identify urgent dental keywords such as pain, emergency, broken tooth, implant, root canal, braces, invisalign, bleeding, swelling, or same day.
6. Prepare a HubSpot contact/deal payload placeholder.
7. Prepare a Google Sheets audit-row payload placeholder.
8. Prepare a Slack alert payload placeholder for high-priority or urgent leads.
9. Prepare a Gmail follow-up draft payload placeholder for all leads.
10. Add manual testing notes inside the workflow.
11. Keep the workflow inactive.

## Input Data

Expected lead fields:

- `lead_id`
- `source`
- `full_name`
- `email`
- `phone`
- `city`
- `clinic_preference`
- `service_interest`
- `message`
- `budget_range`
- `insurance_status`
- `preferred_appointment_window`
- `submitted_at`
- `utm_campaign`
- `utm_source`
- `utm_medium`
- `consent_to_contact`

## Normalization Rules

- Trim whitespace from all text fields.
- Lowercase email addresses.
- Normalize phone number into a readable local format when possible.
- Default missing `source` to `unknown`.
- Default missing `clinic_preference` to `not specified`.
- Convert `consent_to_contact` into a boolean.
- Preserve original message text.
- Create a `normalized_service_interest` field using the best available service category.

## Priority Rules

High priority when any of the following are true:

- Message contains urgent keywords: pain, emergency, same day, bleeding, swelling, broken tooth.
- Service interest includes implant, root canal, invisalign, braces, or orthodontics.
- Preferred appointment window is today, tomorrow, this week, or ASAP.
- Consent to contact is true and phone or email is present.

Medium priority when:

- The lead has complete contact details but no urgent keywords.
- Service interest is general cleaning, checkup, whitening, consultation, or not specified.

Low priority when:

- Contact details are missing.
- Consent to contact is false.
- Message appears spammy or unrelated to dental services.

## Deduplication Requirements

The production version should check for duplicates before creating a new CRM record.

Draft behavior:

- Prepare a `dedupe_key` using email if present, otherwise phone, otherwise lead ID.
- Include a placeholder note for HubSpot lookup by email or phone.
- Do not perform real CRM lookup until credentials are mapped.

## External Systems

Systems expected in production:

- HubSpot CRM
- Google Sheets
- Slack
- Gmail
- Website or Meta lead form webhook

For this draft, external systems should be represented as safe placeholder payloads unless the exact n8n credential and destination are already known.

## Credential Requirements

Needed before production:

- HubSpot private app or OAuth credential
- Google Sheets OAuth credential and target spreadsheet ID
- Slack bot OAuth credential and target channel ID
- Gmail OAuth credential or approved sending account
- Webhook security approach for website or Meta lead intake

Do not hardcode credentials or secrets in the workflow.

## Slack Alert Requirements

Only high-priority leads should generate a Slack alert payload.

Slack payload should include:

- Lead name
- Service interest
- Priority level
- Urgency reasons
- Best contact method
- Clinic preference
- Source campaign
- Suggested next action

The draft should not send the Slack message. It should only prepare the payload.

## Gmail Follow-Up Draft Requirements

All leads should get a follow-up draft payload.

The email draft should:

- Be polite and concise.
- Mention the service interest when available.
- Ask for appointment availability if missing.
- Avoid making medical claims.
- Avoid diagnosing the patient.
- Include a note that urgent symptoms should be handled by calling the clinic directly.

The draft should not send the email automatically.

## Google Sheets Audit Requirements

Prepare an audit-row payload with:

- Timestamp
- Source
- Lead ID
- Name
- Email
- Phone
- City
- Service interest
- Priority
- Urgency reasons
- CRM action placeholder
- Slack alert needed
- Gmail draft prepared

The draft should not write to Google Sheets automatically.

## Error Handling Requirements

The workflow should capture warnings for:

- Missing name
- Missing both email and phone
- Invalid-looking email
- Missing consent to contact
- Empty message and missing service interest
- Possible spam

The workflow should still produce a safe review payload even when warnings exist.

## Manual Test Cases

1. Emergency lead:
   - Message: "I have severe tooth pain and swelling. Need same day help."
   - Expected priority: high.
   - Expected Slack alert payload: yes.

2. Orthodontics lead:
   - Service interest: "Invisalign consultation"
   - Appointment window: "this week"
   - Expected priority: high.
   - Expected Slack alert payload: yes.

3. Routine cleaning:
   - Service interest: "cleaning"
   - Complete contact details.
   - Expected priority: medium.
   - Expected Slack alert payload: no.

4. Bad contact info:
   - Missing email and phone.
   - Expected priority: low.
   - Expected warning: missing contact details.

5. No consent:
   - Consent to contact: false.
   - Expected priority: low.
   - Expected note: do not contact automatically.

## Acceptance Criteria

- Workflow is created as an inactive n8n draft.
- Manual Trigger is used for initial testing.
- Workflow contains clear notes for future webhook replacement.
- Normalized lead fields are produced.
- Priority and urgency reasons are produced.
- CRM, Google Sheets, Slack, and Gmail payload placeholders are produced.
- High-priority leads produce Slack alert payloads.
- Non-high-priority leads do not produce Slack alert payloads.
- Gmail draft payload is prepared but not sent.
- No credentials or secrets are embedded.
- A human reviewer can understand the workflow from node names and notes.

## Production Cutover Notes

Before activation:

- Confirm HubSpot object model and pipeline stage.
- Confirm Google Sheet destination and columns.
- Confirm Slack channel and alert format.
- Confirm Gmail sender account and approval rules.
- Confirm webhook authentication and spam filtering.
- Run test executions with fake leads.
- Review data retention requirements for patient-related inquiries.
- Activate only after client approval.
