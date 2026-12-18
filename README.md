# wb-dab-report

Posts WeBuddhist app analytics from PostHog to the team's Discord channel, written for people without an analytics background. Once they're set up, the reports also show downloads (Airbridge) and crash-free users and notification delivery (Firebase): see [Other sources](#other-sources-airbridge-and-firebase). Everything is about the mobile app.

| Report  | When (IST)                | Cron (UTC)    | Covers                                   | Compared with                  |
|---------|---------------------------|---------------|------------------------------------------|--------------------------------|
| Daily   | Every day, 6:37 AM        | `7 1 * * *`   | Yesterday                                | Nothing: numbers only (see below for the colour bar) |
| Weekly  | Mondays, 6:52 AM          | `22 1 * * 1`  | The Monday to Sunday that just ended     | The week before, in the charts only |
| Monthly | 1st of the month, 7:07 AM | `37 1 1 * *`  | The calendar month that just ended       | The month before, in the charts only |

GitHub runs cron in UTC and starts scheduled runs late when it is busy, worst at the top and half of the hour; in December 2026 the daily run at 03:30 UTC started 6 to 20 hours late. So the times are early and off those slots, but a report can still arrive later than shown. Days are UTC days, the PostHog project's timezone, so a day runs from 5:30 AM to 5:30 AM IST and matches the PostHog dashboard.

The daily report is seven numbers and no comparisons: the six headline numbers and notification opens, plus a live-session line on days when anyone joined one, naming the live event most of them joined (its English title when anyone saw it in English). Its colour bar is the one hint of a trend: green when the day's users are 5% or more above the average of the 7 days before, red when 5% or more below, blue otherwise.

The weekly and monthly reports are kept short: the same headline numbers as the daily report, then three sections of a few lines each, **People**, **What people did** and **New users: their first day**. Every line is that period's own number, with no "vs last week" on it; the charts show the period before. A number from the headline isn't repeated in a section, and the sections use the headline's words ("new users").

The weekly and monthly reports attach three PNG charts drawn on the runner with matplotlib. No data goes to an outside chart service. If Discord refuses the images, the report is posted without them.

## Secrets

Set under **Settings > Secrets and variables > Actions**:

- `POSTHOG_API_KEY`: PostHog personal API key with query access to project 449016.
- `DISCORD_WEBHOOK_URL`: the team channel. Scheduled runs post here.
- `DISCORD_TEST_WEBHOOK_URL`: a test channel. Manual runs post here and fail if it isn't set.

The other sources add one more secret and some variables, listed below.

## Other sources: Airbridge and Firebase

Each source is optional and appears in its own section under the PostHog figures once its settings are in place. If a source fails on a given day, the report still posts, with one line saying that source's figures couldn't be fetched, and the Actions log gets a warning (without numbers).

Secrets go under **Settings > Secrets and variables > Actions > Secrets**, variables under the **Variables** tab on the same page.

| Source | Reports | What it shows | Settings |
|---|---|---|---|
| Airbridge | All | Downloads | Secret `AIRBRIDGE_API_TOKEN`; variables `AIRBRIDGE_APP`, `AIRBRIDGE_TIMEZONE` |
| Firebase Crashlytics | All | Crash-free users, per platform | Variables `FIREBASE_PROJECT_ID`, `BIGQUERY_LOCATION`, plus the Google Cloud sign-in below |
| Firebase Cloud Messaging | All | Share of notifications that reached Android phones | Variables `FIREBASE_PROJECT_ID`, `FIREBASE_ANDROID_APP_ID`, plus the Google Cloud sign-in below |

### Airbridge

1. In Airbridge, open **Settings > Tokens** and copy the **API Token** (not the Tracking Link API Token). The token carries the permissions of the person who made it, so use an Owner or In-house Marketer account; Agency accounts don't see organic installs.
2. Save it as the secret `AIRBRIDGE_API_TOKEN`.
3. Set the variable `AIRBRIDGE_APP` to the app name shown in **Settings > Tokens**, and `AIRBRIDGE_TIMEZONE` to the app timezone shown in **Settings > App Settings**, written like `Asia/Kolkata`.

Airbridge counts days in the app's timezone, not UTC, so its day runs slightly differently from the PostHog figures. It also corrects the previous two days at 9 PM UTC, so the latest day can still rise a little.

### Firebase

**In Firebase** (needs an Owner or Firebase Admin):

1. Move the project to the Blaze plan if it isn't on it. The free BigQuery sandbox deletes data after 60 days and may not support the current Crashlytics export.
2. Open **Project settings > Integrations > BigQuery**, link the project, turn on **Crashlytics**, and tick **Include sessions** (without sessions there's nothing to count crash-free users against). Note the dataset location you choose, for example `US` or `asia-south1`. The first export can take up to 48 hours.
3. Copy the Android app's **App ID** from **Project settings > General > Your apps** (it looks like `1:123456789:android:abc123`).

**In Google Cloud**, give this repository a read-only service account it signs in to without a key. Run these in [Cloud Shell](https://shell.cloud.google.com) for the Firebase project:

```sh
PROJECT_ID=your-firebase-project-id
LOCATION=US                      # the BigQuery dataset location from step 2
REPO_ID=1399693297               # Webuddhist-tech/wb-dab-report
PROJECT_NUMBER=$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')
SA="wb-dab-report@$PROJECT_ID.iam.gserviceaccount.com"

gcloud services enable iam.googleapis.com iamcredentials.googleapis.com sts.googleapis.com \
  cloudresourcemanager.googleapis.com bigquery.googleapis.com fcmdata.googleapis.com --project "$PROJECT_ID"

gcloud iam service-accounts create wb-dab-report --project "$PROJECT_ID" \
  --display-name "Discord reports (read-only)"

# Only this repository's main branch can sign in, matched by its numeric ID so a renamed or reused name can't
gcloud iam workload-identity-pools create github --project "$PROJECT_ID" --location global \
  --display-name "GitHub Actions"
gcloud iam workload-identity-pools providers create-oidc wb-dab-report --project "$PROJECT_ID" \
  --location global --workload-identity-pool github \
  --issuer-uri "https://token.actions.githubusercontent.com" \
  --attribute-mapping "google.subject=assertion.sub,attribute.repository_id=assertion.repository_id,attribute.ref=assertion.ref" \
  --attribute-condition "assertion.repository_id == '$REPO_ID' && assertion.ref == 'refs/heads/main'"
gcloud iam service-accounts add-iam-policy-binding "$SA" --project "$PROJECT_ID" \
  --role roles/iam.workloadIdentityUser \
  --member "principalSet://iam.googleapis.com/projects/$PROJECT_NUMBER/locations/global/workloadIdentityPools/github/attribute.repository_id/$REPO_ID"

# Read-only access: run queries, read the two Firebase datasets, read notification delivery data
gcloud projects add-iam-policy-binding "$PROJECT_ID" --member "serviceAccount:$SA" --role roles/bigquery.jobUser
gcloud projects add-iam-policy-binding "$PROJECT_ID" --member "serviceAccount:$SA" --role roles/firebasecloudmessaging.viewer
for DATASET in firebase_crashlytics firebase_sessions; do
  bq query --project_id "$PROJECT_ID" --location "$LOCATION" --use_legacy_sql=false \
    "GRANT \`roles/bigquery.dataViewer\` ON SCHEMA \`$PROJECT_ID.$DATASET\` TO \"serviceAccount:$SA\""
done

echo "GCP_WORKLOAD_IDENTITY_PROVIDER = projects/$PROJECT_NUMBER/locations/global/workloadIdentityPools/github/providers/wb-dab-report"
echo "GCP_SERVICE_ACCOUNT            = $SA"
```

Then set these variables: `GCP_WORKLOAD_IDENTITY_PROVIDER` and `GCP_SERVICE_ACCOUNT` (the two lines printed at the end), `FIREBASE_PROJECT_ID`, `BIGQUERY_LOCATION`, and `FIREBASE_ANDROID_APP_ID`. If only one platform is exported to BigQuery, also set `CRASHLYTICS_PLATFORMS` to `ANDROID` or `IOS`. Sign-in changes can take 5 minutes to work.

The crash tables are read as `org_pecha_app_ANDROID` and `org_pecha_app_IOS` (from `APP_NAMESPACE` in `wbreport/config.py`). Queries are capped at 2 GB each.

## Run a report by hand

Open **Actions**, pick *Daily report*, *Weekly report* or *Monthly report*, and click **Run workflow**. Leave the date empty for the latest complete day, week or month, or enter any date (`YYYY-MM-DD`) inside the period you want. Manual runs always post to the test channel. A date inside a week or month that isn't over yet gives a preview up to yesterday.

On your own machine (Python 3.11 or newer):

```sh
pip install -r requirements.txt
export POSTHOG_API_KEY=...            # never commit this
python -m wbreport weekly --date 2026-10-01 --dry-run out/   # writes out/weekly.json and the charts
python -m wbreport daily --target test                       # needs DISCORD_TEST_WEBHOOK_URL
```

To include the other sources locally, export the same secrets and variables. For Firebase, `GOOGLE_ACCESS_TOKEN=$(gcloud auth print-access-token)` works if your own Google account can read the datasets. With a date picked, Airbridge and Crashlytics report on that date, and Firebase notifications only if it's within the week Firebase keeps.

## How the numbers are counted

All figures are counts of people or medians across people, computed inside PostHog (or the other source). No names, IDs or per-person rows leave those services. The repository is public, so the script never prints the numbers in the Actions log.

Every PostHog figure leaves out test data: debug builds, builds pointed at a non-production server, and the LBDFI app (app ID `com.webuddhist.lbdfi`), which all send to the same project. Versions before 2.48.0 send no environment or build mode; they were all production builds, so they count.

**Who counts as one user.** A user is one installation of the app. The app gives a phone a new PostHog ID after an expired login, a logout and some updates; someone who then stayed signed out or went on as a guest used to count as a second person (about 17 a day in December 2026, so active users were 6–14% too high). From the app version that sends `install_id` on every event, the reports count installations: an event without it takes the `install_id` its PostHog person sends later in the same day, week or month, and only with neither is the PostHog person used, as before. So two accounts on one phone are one user, and one person on two phones is two. Sign-ups and guest starts still count accounts.

| In the report | Counted as |
|---|---|
| People who opened the app | Unique people with at least one screen view in the mobile app |
| New | People who installed the app for the first time in the period and opened it (a screen appeared within a day of the install). Two kinds of people are left out and count as returning: someone who had installed before and installs again, and someone who signs in to an account they already had (a login within a day of installing, with no welcome setup, which only new accounts get). The daily numbers add up to the weekly and monthly ones. Counted from the install, not the first screen, because the app resets the PostHog ID on logout or an expired login, which would make old users look new |
| Returning | People who used the app in the period and had already used it before: users minus new |
| Daily / weekly / monthly active users | Same as "People who opened the app": unique people with at least one screen view in the day, week or month. Shown as the total after new and returning users |
| Practiced (daily) | Unique people who, on the report day, opened a text in the reader, opened a plan day, started the mala or started the timer |
| Downloads | Airbridge's app installs in the period (its "Installs (App)", in the app's timezone): first installs plus re-installs, counted once the app is opened, once per device per day. Downloads that are never opened aren't counted; the Play Console and App Store Connect have those. Shown only when Airbridge is set up. The latest day can still rise a little after Airbridge's 9 PM UTC correction |
| Total since 25 Sep (monthly report only) | Users: unique people with at least one screen view since tracking started on 25 Sep. Downloads: Airbridge's app installs from 25 Sep to the end of the month |
| Came back | Of last week's (or month's) new users, the share who opened the app again in this one. The group is the same people that period's report counted as "new users" |
| How often they came | Each person's number of days with at least one screen view in the week (one day only, 2–3 days, 4 days or more) or month (one day only, 2–4, 5–14, 15 days or more) |
| Time on screen | Each person's time with the app on screen that day: within each app session, the time from one event to the next, leaving out stretches in the background (from the app going to the background until it opens again). The report shows the middle person (the median: half had it on screen longer, half shorter) and, in the weekly and monthly reports, the share of person-days under a minute and at half an hour or more. Times are rounded to what people can picture (45 sec, 4½ min, 12 min) |
| Read a text, joined a live session, opened a plan | Unique people who opened the reader, entered a live group session, or opened a plan |
| Opened a notification | Unique people who opened the app from a push notification (`push_notification_opened`). Phone reminders the app schedules itself are not counted |
| Followed a space, prayed for a request, asked for prayers | Unique people who followed a space, tapped pray on a prayer request, or posted a prayer request (weekly and monthly) |
| Phones | Each person counted once, under the platform they used most |
| Main reading language | Each reader counted once, under the language they read in most |
| New users: their first day | The period's new users, and what each did from the install to 24 hours after it: signed up (a login followed by the welcome setup) or continued as a guest, with the rest shown as "left"; signed up and finished the welcome setup (in the chart only); read, joined a live session, opened a plan day, or started the mala or timer. Steps are checked one by one, not in a fixed order, and none counts after the 24 hours. "Of those" splits the sign-ups by the method of the person's first login (Google, Apple, phone, email), next to the guests |
| Crash-free | Of the app installations that opened the app (Firebase sessions), the share that had no crash closing the app. Firebase exports this once a day at no fixed time, so the daily report shows the day before yesterday, and a week or month stops there too |
| Notifications reached | Firebase's share of notifications delivered to Android phones that share usage data with Google, weighted across all messages. It runs up to 5 days behind and has no iPhone figures. Weekly and monthly reports show the latest days Firebase has |

Tracking went live on 25 Sep 2026 (`TRACKING_START` in `wbreport/config.py`). A week or month that starts before that date is only partly tracked; the charts say so when they show it as the period before.

## Keeping the schedules running

GitHub turns off scheduled workflows in a public repository after 60 days without a commit, and emails the admins first. If that happens, re-enable each workflow from the Actions tab.
