# GOV.UK Mobile UI Tests

Automated end-to-end tests for the GOV.UK mobile app using [Maestro](https://maestro.mobile.dev/), targeting both iOS and Android from a single test suite. Includes API-level schema validation via a Maven/Java module.

## Project Structure

```
├── flows/                          Maestro test flows
│   ├── onboarding-select-topics.yaml   Top-level test (has launchApp:)
│   ├── onboarding-skip-topics.yaml
│   ├── returning-user-can-edit-topics.yaml
│   ├── returning-user-selected-topics-and-analytics-pref-persisted.yaml
│   ├── auth/                       Sign-in flow (email, password + 2FA)
│   ├── onboarding/                 Onboarding steps (accept terms, etc.)
│   ├── topics/                     Topic selection/validation steps
│   ├── settings/                   Settings validation steps
│   ├── device-specific/            Platform-specific implementations
│   │   ├── Android/
│   │   └── iOS/
│   └── e2e/                        End-to-end flows combining API + UI
│
├── accessibility/                  Accessibility checks (see run-accessibility.sh)
│   ├── journeys/                   Screens to check: existing flows in order
│   └── steps/                      Extra steps the journeys need
│
├── scripts/                        Helper scripts for test automation
│   ├── generate-totp.js            TOTP code generator (unused — see run-tests.sh)
│   └── a11y-audit.py               WCAG checks and report for run-accessibility.sh
│
├── api-tests/                      Maven/Java API tests (schema validation)
│   └── src/
│       ├── main/java/              API client and models
│       └── test/java/              JUnit 5 test classes
│
├── .github/workflows/              CI pipelines (smoke + regression)
├── config.yaml                     Maestro workspace config
├── run-tests.sh                    Test runner (loads .env + generates TOTP code)
├── run-accessibility.sh            Accessibility checks (WCAG 2.2) on the same flows
├── run-e2e.sh                      Full e2e pipeline script (API + UI)
└── .env.example                    Environment variable template
```

## Prerequisites

- Python 3 (for TOTP code generation — pre-installed on macOS)
- Java JDK 17+ ([Homebrew](https://formulae.brew.sh/formula/openjdk) or [ASDF](https://asdf-vm.com/))
- [Maestro CLI](https://maestro.mobile.dev/getting-started/installing-maestro)
- [Maven](https://maven.apache.org/) (for API tests only)
- A running iOS simulator or Android emulator with the GOV.UK app installed

### iOS Setup

```shell
# Build the app for the iOS simulator
xcrun xcodebuild -scheme 'GovUK' \
  -project 'GovUK.xcodeproj' \
  -configuration Debug \
  -sdk 'iphonesimulator' \
  -destination 'generic/platform=iOS Simulator' \
  -derivedDataPath \
  build

# Start an iOS simulator via Maestro
maestro start-device --platform ios
```

### Android Setup

```shell
# Build the debug APK
./gradlew assembleDebug

# Start an Android emulator via Maestro and install the app
maestro start-device --platform android
adb install app/build/outputs/apk/debug/app-debug.apk
```

## Environment Setup

### 1. Create a GOV.UK One Login test account

Create a test account on the GOV.UK staging environment:

1. Install the dev build of the app (`uk.gov.govuk.dev`) on your emulator/simulator
2. Launch the app and go through the sign-in flow
3. Choose **"Create a GOV.UK One Login"**
4. Enter your test email address and a password
5. When asked to set up 2FA, choose **"Authenticator app"**
6. On the QR code screen, tap **"I cannot scan the QR code"** to reveal the secret key
7. Copy the secret key (remove any spaces) — you'll need this for your `.env` file
8. You now need a 6-digit code to complete the setup. Generate one by running:
   ```shell
   ./scripts/generate-totp-code.sh YOUR_SECRET_KEY
   ```
   Replace `YOUR_SECRET_KEY` with the secret from step 7 (no spaces). The code refreshes every 30 seconds, so enter it promptly.

### 2. Configure environment variables

```shell
cp .env.example .env
```

Edit `.env` with your test account credentials:

```
GOVUK_EMAIL=your-email@example.com
GOVUK_PASSWORD=your-password
GOVUK_TOTP_SECRET=YOURSECRETKEYHERE
```

Do **not** commit `.env` — it is in `.gitignore`.

| Variable | Description |
|----------|-------------|
| `GOVUK_EMAIL` | Test account email for the sign-in flow |
| `GOVUK_PASSWORD` | Test account password |
| `GOVUK_TOTP_SECRET` | TOTP secret key from authenticator app setup (spaces removed) |
| `BASE_URL` | Backend API base URL (for API tests, default: `https://mobile.api.gov.uk`) |

### How 2FA automation works

The GOV.UK app requires two-factor authentication via an authenticator app on every sign-in. Instead of using a phone or authenticator app, the `run-tests.sh` wrapper script generates a fresh 6-digit TOTP code from the secret key using Python before each test run. This code is passed to Maestro as an environment variable (`GOVUK_TOTP_CODE`) and entered automatically during the sign-in flow.

This uses the same TOTP algorithm (RFC 6238) as any authenticator app — no external services or paid tools required.

## Running Tests

Always use the wrapper script to run tests — it loads `.env` and generates the TOTP code:

```shell
# Run a specific test flow
./run-tests.sh flows/onboarding-select-topics.yaml (example test)

# Run all tests
./run-tests.sh flows/

# Run tests filtered by tag
./run-tests.sh --include-tags=end-to-end /flows

# Continuous mode — re-runs on file changes (useful during development)
./run-tests.sh -c flows/onboarding-select-topics.yaml
```

> **Note:** Running `maestro test` directly will not work because Maestro does not auto-load `.env` files. The wrapper script is required to inject credentials and the TOTP code.

### API Tests

```shell
cd api-tests
mvn test
```

### Full End-to-End Pipeline (API + UI)

The `run-e2e.sh` script validates topics against the API schema, then runs the Maestro UI flow to verify the app matches:

```shell
./run-e2e.sh
```

This runs in two steps:
1. **API schema validation** — Maven tests fetch topics from the backend and export the expected list
2. **Maestro UI verification** — a Maestro flow asserts the app displays the same topics

### Accessibility Checks

`run-accessibility.sh` checks the app against WCAG 2.2 using the existing flows; no test flows change.

```shell
# Screen checks: walk the onboarding journey and check each screen
./run-accessibility.sh

# The same with accessibility settings on (put back afterwards)
./run-accessibility.sh --large-text
./run-accessibility.sh --dark --contrast

# Run existing tests with a setting on, e.g. to see if journeys still work with the largest text
./run-accessibility.sh --large-text flows/onboarding-select-topics.yaml
```

**Screen checks** run each line of a journey file (`accessibility/journeys/onboarding.txt`: an existing flow, then the screen it leads to). After each flow, they save a screenshot and the screen's accessibility tree (`maestro hierarchy`). `scripts/a11y-audit.py` then checks these:

| Check | WCAG 2.2 |
|-------|----------|
| The screen has content a screen reader can read | 1.3.1, 4.1.2 |
| Every tap target has an accessible name | 4.1.2 |
| Tap targets are at least 24×24 (or well spaced); inline links are exempt | 2.5.8 (AA) |
| Tap targets under 44×44 pt / 48×48 dp (advice only) | 2.5.5 (AAA), platform guidance |
| Tap targets with the same name | 2.4.4, 2.4.6 |
| Tap targets hidden under another, e.g. a list under sticky buttons | 2.4.11 (AA) |
| Text inside a button stays inside it (useful with `--large-text`) | 1.4.4 (AA) |
| Android: the accessible name includes the visible text | 2.5.3 |

The report is `test-output/accessibility/report.html`: a screenshot of each screen with problems outlined, and a list of what still needs manual testing (contrast, headings, reading order with VoiceOver / TalkBack, etc.). `accessibility.xml` is the same as JUnit. The script exits 1 on errors; set `A11Y_FAIL_ON=warning` to fail on warnings too, or `none` to only report.

Limits: on iOS, Maestro doesn't report element roles (button, heading, image), so tap targets are found from links and from the text the flows tap on. Only what's on screen is checked, not further down a scrolling list. Sign-in pages (One Login, web) aren't checked. To check other screens, add a journey file under `accessibility/journeys/` and pass it: `./run-accessibility.sh accessibility/journeys/<name>.txt`.

## Tagging Convention

| Tag | Purpose |
|-----|---------|
| `end-to-end` | Multi-step user journeys |
| `e2e` | Cross-layer tests (API + UI) |

## CI Pipelines

| Workflow | Trigger | What it runs |
|----------|---------|--------------|
| **Smoke Tests** | Push/PR to `main` | Tagged `smoke` flows (currently being set up) |
| **Regression Tests** | Daily at 06:00 UTC + manual | Tagged `end-to-end` flows on iOS (macOS runner, iPhone simulator) and Android (Linux runner, emulator) |

The regression workflow checks out and builds the dev app from `govuk-mobile-ios-app` and `govuk-mobile-android-app`, installs it, writes `.env` from repository secrets and runs `run-tests.sh`. The report (`test-output/`) is uploaded as a workflow artifact on every run.

Repository secrets it needs (**Settings → Secrets and variables → Actions**):

| Secret | Used for |
|--------|----------|
| `GOVUK_EMAIL` | One Login staging test account email |
| `GOVUK_PASSWORD` | One Login staging test account password |
| `GOVUK_TOTP_SECRET` | The account's authenticator-app secret (2FA) |
| `CI_ACCESS_USERNAME` | GitHub user that owns the token below (Android build) |
| `CI_ACCESS_TOKEN` | Classic token with `read:packages`, for the app's GitHub Packages dependency (Android build) |

## Conventions

- **App ID:** `uk.gov.govuk.dev` is hardcoded in each flow file's `appId` field so flows are self-contained.
- **Platform handling:** Small differences use inline `when: platform:` conditionals. Larger divergences get separate files under `flows/device-specific/Android/` and `flows/device-specific/iOS/`.

## Useful Maestro Commands

```shell
maestro studio          # GUI to inspect the app's element hierarchy
maestro hierarchy       # JSON dump of the app element tree
maestro test -c file    # Continuous mode — re-runs on file save
```