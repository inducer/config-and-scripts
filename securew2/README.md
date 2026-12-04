# UIUC JoinNow replacement

`joinnow-uiuc.py` is a small, independent implementation of the UIUC enrollment
and Wi-Fi setup in `SecureW2_JoinNow.run`. Keep `joinnow-uiuc.json` beside it;
that file contains only extracted public configuration and CA certificates.
Neither file needs the original installer at runtime.

## Usage

Requires `uv` and a browser; Wi-Fi setup also requires NetworkManager and
`nmcli`. The script's PEP 723
metadata declares Python 3.11+, `cryptography`, and `pytest`; `uv run` manages an
isolated Python environment and installs the Python dependencies automatically.
The first run may need network access to download dependencies (and a suitable
Python version if necessary). Once cached, use `uv run --offline` to prevent
uv downloads. Run as your normal desktop user, not with `sudo`. NetworkManager
may request authorization through your desktop's polkit agent.

```sh
# Read-only plan; no enrollment requests or NetworkManager changes.
uv run joinnow-uiuc.py

# Authenticate, enroll, create profiles, then activate IllinoisNet.
uv run joinnow-uiuc.py --apply

# Enroll and save PEM credentials only; never access NetworkManager.
uv run joinnow-uiuc.py --enroll-only

# Create profiles but skip explicit Wi-Fi activation.
uv run joinnow-uiuc.py --apply --no-connect

# Use an existing, valid PEM certificate and its unencrypted PEM private key.
# This avoids browser authentication and certificate issuance entirely.
uv run joinnow-uiuc.py --apply --reuse /path/to/client.key /path/to/client.pem
```

`--enroll-only` performs browser authentication and certificate issuance, then
prints the saved key/certificate paths and certificate identity. It creates no
Wi-Fi profiles, writes no RADIUS CA bundle, and does not invoke `nmcli` or change
Wi-Fi state. It is mutually exclusive with `--apply` and cannot be combined with
`--no-connect`. It supports `--directory`, `--description`, `--auth-timeout`, and
`--reuse KEY CERT`; with `--reuse`, it only validates and copies existing
credentials, without authentication or issuance. The default invocation remains
a read-only plan.

### PKCS#12 export

Add `--pkcs12` to package the certificate and private key into an encrypted `.p12`
file using the existing Python `cryptography` dependency; no OpenSSL command or
additional dependency is needed:

```sh
uv run joinnow-uiuc.py --enroll-only --pkcs12 --description "Android phone"

# Package existing PEM credentials without issuing another certificate.
uv run joinnow-uiuc.py --enroll-only --pkcs12 --reuse /path/to/client.key /path/to/client.pem
```

The script prompts for a nonempty export password twice before enrollment. The
password is not accepted as a command-line argument or saved to disk. The `.p12`
is written in the current working directory with the same filename stem as the
saved PEM certificate and 0600 permissions; existing files are never overwritten.
The PEM files remain in the protected credential directory (`--directory` only
controls that directory, not the `.p12` destination). `--pkcs12` also works
with `--apply`; without either execution mode, the script remains a read-only
plan and does not prompt or export.

The package contains only the client certificate and its private key, not the
RADIUS-server CA bundle or any additional client-chain certificates. It does not
configure server trust. The original unencrypted PEM key remains on disk, so
protect it and its backups even after export. If packaging fails, saved PEM
credentials remain available; use `--reuse` to retry without another issuance.

### Android

Generate a `.p12` with `--enroll-only --pkcs12`. Transfer the file securely and import it
as a Wi-Fi certificate in Android Settings. (Just clicking on the file should
bring up the certificate installer.) Make sure to install as "Wi-Fi certificates".
Configure "IllinoisNet", configure as follows:

- EAP: TLS
- CA certificate: use system
- Minimum TLS version: 1.2 if you're paranoid
- Domain: `wireless.illinois.edu`
- User certificate: should offer one that matches your NetID
- Identity: Your NetID

Never disable server certificate validation. Android's exact settings vary by
device. This workflow does not provision Android automatically, and UIUC's
acceptance of a certificate enrolled with this Linux configuration on Android
has not been tested. Prefer a separate certificate for each device. Remove
temporary PKCS#12 transfer copies after import; they contain the private key.

### macOS (untested)

Enrollment-only mode is intended to run on macOS without NetworkManager. From
this directory, with `uv` installed, run as your normal user:

```sh
uv run joinnow-uiuc.py --enroll-only --pkcs12 --description "MacBook"
```

**This workflow has not been tested on macOS:** browser SSO, enrollment policy,
Keychain import, and Wi-Fi connectivity are unverified. The enrollment request
still identifies the device as `Linux` / `PC`; `--description` is only a label
and does not override those fields. UIUC may enforce device-specific policies.

1. Import the printed `.p12` file into Keychain Access using its export password.
   The login keychain is generally appropriate for a normal user-session
   connection; system-wide or pre-login connectivity requires separate setup.
2. Configure `IllinoisNet` for WPA2-Enterprise / EAP-TLS using the imported client
   identity and the printed certificate identity. Optionally configure `eduroam`
   with the same university server-trust requirements.
3. Validate the RADIUS server against the appropriate trusted CA certificates and
   `wireless.illinois.edu`. Importing the `.p12` alone does **not** enforce those
   requirements. Do not mark the client certificate "Always Trust" or blindly
   accept a server-certificate prompt. A correctly constructed `.mobileconfig`
   Wi-Fi profile is the repeatable way to specify EAP-TLS, server names, and CA
   trust; this script does not generate or install one.

Only `--enroll-only` is intended for macOS; `--apply` remains Linux/NetworkManager
specific. Prefer a separate certificate per device and remove temporary `.p12`
transfer copies after import. Older OS versions may not support the modern
PKCS#12 encryption selected by `cryptography`; legacy encryption is not enabled.

### Enrollment and Wi-Fi behavior

An existing internet connection is necessary for enrollment. The browser signs
in through `illinois-auth.securew2.com`; a random-state-checked callback listens
on IPv4 loopback for up to five minutes. The redirect uses `http://localhost:PORT/`,
matching the vendor client's fallback implementation. If browser/IdP policy
rejects this redirect, enrollment cannot proceed using this implementation;
it does not scrape browser windows or bypass SSO. No university password is
collected by this script. Its one-time SSO code is submitted to
`pki-services.securew2.com` over system-trusted HTTPS.

`--no-connect` skips explicit activation, but the new IllinoisNet profile has
autoconnect enabled, so NetworkManager can still activate it automatically.
Activating IllinoisNet can disconnect the currently active Wi-Fi connection.

## What was in the installer

The original was **not executed**, nor were any of its Python modules imported.
Its 2,159-byte shell prefix was read as data. Its gzip/tar payload was unpacked
with Python's data extraction filter in a `TemporaryDirectory` and removed after
inspection. The archive contains Python source and a DER CMS/PKCS#7 signed
configuration. The XML is plaintext inside that signed container, not encrypted.
The XML was extracted as data; its CMS signature was not independently verified.
The included SHA-1 CA fingerprints are consistency checks from that same input,
not independent authentication of its provenance.

Source SHA-256:

```text
966be525b66ad05c37a4dab8cb2a4eaba7076cfa385e78a74987ff64d17248ac
```

The launcher chooses an interpreter, refuses root, extracts its payload, and
runs `main.py`. The bundled application identifies itself as JoinNow for Linux
3.2.1. Its active Linux implementation:

1. Reports device/configuration information to SecureW2.
2. Performs browser SSO and software RSA-2048 certificate enrollment using
   SecureW2 JSON protocol 1.4 (`getVersion`, `challengeRequest`, `enroll`).
3. Writes five configured CA certificates beneath `~/.joinnow`.
4. Deletes existing profiles for each target SSID, toggles Wi-Fi, and creates
   NetworkManager EAP-TLS profiles:
   - `IllinoisNet`: automatic connection.
   - `eduroam`: manual connection.
   - Both: WPA2 Enterprise, AES/CCMP, bundled CAs, and
     `wireless.illinois.edu` server-domain suffix validation.
5. Attempts a connection and sends success/failure reports.

The XML also requests enabling Wi-Fi and removing `IllinoisNet_Guest`, but the
bundled Linux `ActionFactory` does not register either action type, so they are
no-ops there. Although the XML mentions system certificate installation, the
Linux implementation writes local PEM files; it does not modify the system CA
store. TPM is explicitly disabled for this enrollment profile.

## Intentional differences and security considerations

- No cloud reporting, X11 title scraping, browser minimization, legacy Python
  compatibility, dependency scanning, or secret-service/TPM integration.
- Minimal enrollment metadata: random client ID, application identity, OS/kernel,
  architecture, optional `--description`, and the original configuration IDs.
  No MAC address, hostname, or IP inventory is submitted as enrollment metadata.
  The remote services necessarily still see the connecting public IP. Whether
  server-side policy accepts this reduced metadata has not been tested live.
- A fresh RSA key and CSR are generated locally. The CSR uses the original
  `anonymous` subject, SHA-256 signature, digital-signature/non-repudiation key
  usage, and client-auth extended usage. Only the CSR goes to the server;
  the private key stays local.
- The returned certificate's key match and current validity are checked before
  installation. Its identity is selected from UPN, email SAN, then common name,
  as in the vendor client. Enrollment relies on HTTPS to authenticate issuance;
  there is no additional local client-certificate chain validation.
- Credentials are stored in `~/.local/share/joinnow-uiuc` (0700); files are 0600.
  **Private keys are unencrypted on disk.** This avoids saving an encryption
  password in a NetworkManager profile or depending on a desktop secret service.
  Use full-disk encryption and protect backups. The vendor client instead uses
  encrypted key storage integrated with a secret service.
- NetworkManager profiles are restricted to the invoking user and reference
  those credential files. Keep that directory in place.
- Existing profiles, including guest profiles, are not deleted. New profiles
  have fresh UUIDs and names ending in `(JoinNow Python)`. Repeated runs create
  additional profiles and, unless `--reuse` is supplied, issue another certificate.
  Old certificates are not renewed, revoked, or automatically removed. Avoid
  repeated enrollment: the university may impose a certificate limit.
- If configuration or activation fails, saved credentials and any profiles
  already created remain available for recovery. There is no automatic rollback.
  Profile UUIDs are printed as they are created; remove unwanted profiles with
  `nmcli connection delete uuid UUID`. Do not remove credential files still used
  by profiles you retain.
- RADIUS certificate validation is never disabled. CA certificates are local
  to these profiles, not installed as global trust anchors.

## Validation

```sh
uv run joinnow-uiuc.py --test
```

The pytest tests are embedded in `joinnow-uiuc.py`; `--test` runs only that file
and exits without invoking enrollment or configuration. They use pytest fixtures,
parametrized error cases, mock HTTP responses, a simulated callback server, generated test
certificates, temporary files, and mocked `nmcli` calls. They cover the read-only
plan, protocol/version/error handling, CSR/enrollment format, key matching,
identity extraction, file permissions, CA fingerprints, OAuth state handling,
the enrollment-only path (including reuse and conflicting options), encrypted
PKCS#12 round trips, wrong-password rejection, export permissions and overwrite
protection, password confirmation failures before enrollment,
and the generated Wi-Fi security settings. Where libnm/GLib are installed, two
additional cases test the real library's secret requirements for unencrypted
keys with password flags `0` and `4`, without contacting NetworkManager. These
cases are skipped if the native libraries are unavailable. No live login,
certificate issuance, or Wi-Fi changes are part of validation.

The original eight unittest tests were converted to pytest (ten cases after
parametrizing error responses). Both generated profiles were also
accepted by the installed `nmcli --offline connection add` parser using temporary
test credentials. Offline parsing does not contact NetworkManager or install a
profile; live server policy, desktop authorization, and Wi-Fi connectivity remain
unverified.
