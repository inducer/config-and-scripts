# UIUC certificate enrollment and Wi-Fi setup

`joinnow-uiuc.py` is an independent replacement for the certificate enrollment
and Linux Wi-Fi setup in UIUC's `SecureW2_JoinNow.run`. It has two distinct modes:

| | Credential-only mode | NetworkManager mode |
|---|---|---|
| Command | `--enroll-only` | `--apply` |
| Purpose | Obtain credentials to import on another device or configure manually | Obtain credentials and configure this Linux machine's Wi-Fi |
| Requires NetworkManager / `nmcli` | No | Yes |
| Browser SSO and certificate issuance | Yes, unless `--reuse` is supplied | Yes, unless `--reuse` is supplied |
| Saves PEM certificate and private key | Yes | Yes |
| Optional encrypted `.p12` export | `--pkcs12` | `--pkcs12` |
| Creates or activates Wi-Fi profiles | Never | Yes |

**No mode selected means a read-only plan:** no enrollment, credential export,
or NetworkManager changes. `--enroll-only` and `--apply` are mutually exclusive.

Keep `joinnow-uiuc.json` beside the script. It contains public configuration and
CA certificates, not credentials. The original installer is not needed at runtime.
All commands below assume your current directory is `securew2/`.

## Requirements

Both modes require:

- `uv`, which manages Python 3.11+ and the declared `cryptography` and `pytest`
  dependencies automatically.
- A browser and an existing internet connection for new enrollment. `--reuse`
  skips authentication and issuance.
- A normal user account: do not run the script with `sudo` or as root.

The first run may download dependencies and Python. Once cached,
`uv run --offline ...` prevents uv downloads; it does **not** prevent enrollment
requests when you select an execution mode without `--reuse`.

Credential-only mode is independent of the Wi-Fi manager: it can run on a
computer other than the device that will use the certificate. It is intended
for Linux and macOS (macOS is untested), rather than literally every OS. The
current code uses Unix user-ID and permission APIs, so native Windows execution
is not supported; running it directly on Android would require additional setup
and testing. You can instead enroll on a computer and transfer the exported
credentials to Android.

NetworkManager mode additionally requires Linux, NetworkManager, and `nmcli`.
Your desktop's polkit agent may request authorization to create profiles.

## 1. Credential-only mode: enroll here, configure Wi-Fi elsewhere

Use this mode for Android, macOS, or any manual EAP-TLS setup. It performs browser
SSO, generates a private key locally, obtains a client certificate, and prints
the saved paths and certificate identity. It never calls `nmcli`, writes a RADIUS
CA bundle, or changes Wi-Fi state.

```sh
# Obtain PEM credentials only.
uv run joinnow-uiuc.py --enroll-only

# Also create an encrypted file suitable for importing on another device.
uv run joinnow-uiuc.py --enroll-only --pkcs12 --description "Android phone"
```

`--description` is an enrollment label, not a platform selector. The request
currently identifies the device as `Linux` / `PC`, even when run elsewhere or
intended for another device. UIUC's server-side device policies may affect
whether this workflow is accepted. Prefer a separate certificate for each device.

### Output files and PKCS#12 export

| File | Location | Protection |
|---|---|---|
| `client-<random>.key` | `~/.local/share/joinnow-uiuc/`, or `--directory DIR` | **Unencrypted** PEM private key; mode `0600` |
| `client-<random>.pem` | Same credential directory | PEM client certificate; mode `0600` |
| `client-<random>.p12` | **Current working directory**, only with `--pkcs12` | Password-encrypted certificate and private key; mode `0600` |

The credential directory must be owned by you and have no group/other permission
bits; new directories are created with mode `0700`. `--directory` does not change
the `.p12` destination. New
 credentials use random filenames, and existing files
are never overwritten.

`--pkcs12` uses the existing Python `cryptography` dependency; no OpenSSL command
is needed. It asks for a nonempty password twice before enrollment. The password
is not accepted on the command line or saved to disk. Without `--apply` or
`--enroll-only`, this option still leaves the script in read-only plan mode.

The `.p12` contains only the client certificate and its private key: no additional
client-chain certificates, RADIUS CA bundle, or Wi-Fi configuration. Importing it
**does not configure server trust**. By default, `--pkcs12` uses modern encryption
selected by `cryptography`. Some importers, including some macOS Keychain
versions, may reject that format.

Use `--pkcs12-compatible` to opt into legacy protection for those importers. It
implies `--pkcs12` (supplying both is also allowed), uses the same password prompts
and output location, and remains a read-only plan without an execution mode.
The compatible format uses SHA-1/3DES PKCS#12 PBE with 50,000 KDF rounds and a
SHA-1 MAC. This is weaker protection for the exported private key, so prefer the
modern default unless compatibility requires otherwise. It does not change the
certificate's signature or Wi-Fi TLS settings.

The unencrypted PEM key remains on disk after export. Protect the computer and
its backups, preferably with full-disk encryption. Transfer `.p12` files securely
and remove temporary transfer copies after import. If export fails, saved PEM
credentials remain available for another attempt with `--reuse`.

### Reuse existing credentials without issuing another certificate

```sh
uv run joinnow-uiuc.py --enroll-only --pkcs12 \
  --reuse /path/to/client.key /path/to/client.pem
```

This validates and copies a matching, currently valid PEM certificate and its
unencrypted PEM key into the credential directory, then exports the `.p12`.
It does not open the browser or contact the enrollment service. Omit `--pkcs12`
if you only want the validated PEM copies.

### Android: manual import and Wi-Fi setup

1. Generate a `.p12` with `--enroll-only --pkcs12` and transfer it securely.
2. Open Android's certificate installer and install it as a **Wi-Fi certificate**.
   Opening the file may launch the installer; settings and labels vary by device.
3. Configure `IllinoisNet` with:

   | Setting | Value |
   |---|---|
   | EAP method | TLS |
   | CA certificate | Use system certificates, if they validate the university's actual RADIUS chain; otherwise install/select the appropriate Wi-Fi CA |
   | Domain | `wireless.illinois.edu` |
   | User certificate | The imported certificate matching your identity |
   | Identity | The certificate identity printed by the script; use your NetID if that is the issued identity |

   If offered, a minimum TLS version of 1.2 avoids older TLS versions. Never
   disable server certificate validation. The system-CA option is not identical
   to the Linux mode's explicit CA bundle.

For `eduroam`, use the same UIUC server-trust requirements. This script does not
automatically provision Android. UIUC's acceptance of credentials enrolled with
this Linux configuration on Android has not been verified by the offline tests.

### macOS: manual import and Wi-Fi setup (untested)

```sh
uv run joinnow-uiuc.py --enroll-only --pkcs12 --description "MacBook"
```

**The macOS workflow has not been validated end to end.** A tester reported
`OSStatus -26276` when importing a modern-format bundle after entering its
password. This is consistent with a PKCS#12 format compatibility issue, but the
error alone does not establish the cause. The compatibility workaround below
has not been verified on macOS. The `Linux` / `PC` enrollment metadata caveat
above applies even when executing the script on a Mac.

If Keychain rejects the bundle, re-export the **existing PEM credentials** rather
than enrolling again:

```sh
uv run joinnow-uiuc.py --enroll-only --pkcs12-compatible \
  --reuse /path/to/client.key /path/to/client.pem
```

Substitute the paths printed by the earlier run. Choose a strong ASCII-only
export password to rule out password-encoding differences during troubleshooting.
The newly generated `.p12` is saved in your current directory; import that file
into the login keychain. If it still fails, record the macOS version and importer
used. Protect the bundle and remove temporary transfer copies after import.

1. Import the printed `.p12` file into Keychain Access using the export password.
   The login keychain is generally appropriate for a user-session connection;
   system-wide or pre-login connectivity requires separate configuration.
2. Configure `IllinoisNet` for WPA2-Enterprise / EAP-TLS with the imported client
   identity and the certificate identity printed by the script. Optionally
   configure `eduroam` with the same UIUC server-trust requirements.
3. Ensure RADIUS validation uses the appropriate CA certificates and
   `wireless.illinois.edu`. Importing the client identity alone does not enforce
   this. Do not mark the client certificate "Always Trust" or blindly accept a
   server-certificate prompt.

A correctly constructed `.mobileconfig` Wi-Fi profile is the repeatable way to
specify EAP-TLS, server names, and CA trust on macOS. This script does not generate
or install one. Do not use `--apply` on macOS: it requires NetworkManager.

## 2. NetworkManager mode: configure this Linux computer

Use `--apply` when this machine should connect using NetworkManager:

```sh
# Authenticate, save credentials, create profiles, and activate IllinoisNet.
uv run joinnow-uiuc.py --apply

# Create profiles without explicitly activating a connection.
uv run joinnow-uiuc.py --apply --no-connect

# Configure Wi-Fi using existing credentials instead of enrolling again.
uv run joinnow-uiuc.py --apply \
  --reuse /path/to/client.key /path/to/client.pem
```

The script creates two user-restricted profiles:

| Setting | `IllinoisNet` | `eduroam` |
|---|---|---|
| Authentication | EAP-TLS | EAP-TLS |
| Security | WPA2 Enterprise, AES/CCMP | WPA2 Enterprise, AES/CCMP |
| Automatic connection | Enabled | Disabled |
| RADIUS trust | Bundled CA certificates | Bundled CA certificates |
| Server-domain suffix | `wireless.illinois.edu` | `wireless.illinois.edu` |

The profiles reference PEM credentials and a RADIUS CA bundle in the credential
directory. **Keep those files in place.** CA trust is local to the profiles; the
script does not add global trust anchors or disable server validation.

By default, the script enables Wi-Fi and explicitly activates `IllinoisNet`,
which can disconnect your current Wi-Fi connection. `--no-connect` skips those
explicit activation steps, but the new `IllinoisNet` profile still has autoconnect
enabled and NetworkManager may activate it automatically. `--no-connect` cannot
be combined with `--enroll-only`.

Existing profiles, including guest profiles, are not deleted. New profiles have
fresh UUIDs and names ending in `(JoinNow Python)`. Repeated `--apply` runs create
additional profiles, even with `--reuse`. Add `--pkcs12` if you also want an
encrypted export in the current working directory.

If setup fails, saved credentials and any profiles already created remain;
there is no automatic rollback. Profile UUIDs are printed as they are created.
Remove an unwanted profile with `nmcli connection delete uuid UUID`, substituting
its actual UUID. Do not remove files still referenced by profiles you retain.

## Shared enrollment behavior and options

| Option | Meaning |
|---|---|
| `--reuse
 KEY CERT` | Validate and copy existing credentials; skip SSO and issuance |
| `--pkcs12` | Also export a modern encrypted `.p12` to the current working directory |
| `--pkcs12-compatible` | Export with weaker legacy SHA-1/3DES protection for import compatibility; implies `--pkcs12` |
| `--directory DIR` | Change the PEM credential directory; default `~/.local/share/joinnow-uiuc` |
| `--description TEXT` | Add a device description to a new enrollment |
| `--auth-timeout SECONDS` | Browser callback timeout; default 300, must be positive |

New enrollment opens `illinois-auth.securew2.com` in a browser. An IPv4 loopback
callback checks random state and uses `http://localhost:PORT/`, matching the
vendor's fallback implementation. If browser/IdP policy rejects this redirect,
this implementation cannot proceed; it does not scrape browser windows or bypass
SSO. The script never collects your university password. Its one-time SSO code
is sent to `pki-services.securew2.com` over system-trusted HTTPS.

A fresh RSA-2048 key and CSR are generated locally. The CSR uses the original
`anonymous` subject, SHA-256 signature, digital-signature/non-repudiation key
usage, and client-auth extended usage. Only the CSR is sent for issuance
, not
the private key. The returned certificate is checked for key match and current
validity. Identity is selected from UPN, email SAN, then common name. Issuance
relies on HTTPS; there is no additional local client-certificate chain validation.

Enrollment submits a random client ID, application identity, hardcoded Linux/PC
labels, kernel/version and architecture information, optional description, and
original configuration IDs. It does not submit MAC address, hostname, or IP
inventory; services still see your public IP. Acceptance of this reduced metadata
has not been tested live. Cloud reporting, browser manipulation, secret-service
integration, and TPM support are omitted.

Neither mode renews, revokes, or automatically removes old certificates. Each
execution without `--reuse` requests another certificate. Avoid unnecessary
issuance: the university may impose a certificate limit.

## Offline tests and verification limits

```sh
uv run joinnow-uiuc.py --test
```

The embedded pytest suite runs only this script and exits without live enrollment
or Wi-Fi changes. It covers read-only planning, protocol and error handling,
CSR format, key matching, identity extraction, file permissions, CA fingerprints,
callback state checks, credential-only execution and reuse, conflicting options,
modern and compatible PKCS#12 round trips, legacy PBE format selection,
wrong-password rejection, password confirmation, export location and overwrite
protection, and generated NetworkManager security settings.

Two additional cases exercise real libnm/GLib secret handling for unencrypted keys
without contacting NetworkManager; they are skipped when those libraries are
unavailable. Generated profiles have also been accepted by `nmcli --offline
connection add` using temporary test credentials. This checks parsing, not
installation or connectivity. Live server policy, desktop authorization, and
Wi-Fi connectivity are not established by these tests; macOS remains untested.

## Configuration provenance

The configuration was extracted as data from `SecureW2_JoinNow.run`, identified
as JoinNow for Linux 3.2.1. The installer was not executed and its Python modules
were not imported. Its 2,159-byte shell prefix was read as data, and its gzip/tar
payload was unpacked with Python's data extraction filter into a temporary
directory that was removed afterward.

The bundled DER CMS/PKCS#7 container holds plaintext XML. Its signature was not
independently verified. The JSON's SHA-1 CA fingerprints are consistency checks
from that same source, not independent authentication of provenance.

Original installer SHA-256:

```text
966be525b66ad05c37a4dab8cb2a4eaba7076cfa385e78a74987ff64d17248ac
```

The vendor's active Linux implementation reports device/configuration details,
performs SecureW2 JSON protocol 1.4 enrollment (`getVersion`, `challengeRequest`,
`enroll`), writes five CAs under `~/.joinnow`, deletes target-SSID profiles,
toggles Wi-Fi, creates EAP-TLS profiles, attempts a connection, and reports the
result. This replacement deliberately avoids that reporting and destructive
profile replacement.

The XML also requests enabling Wi-Fi and removing `IllinoisNet_Guest`, but the
bundled Linux action factory does not implement those actions. Its certificate
installation writes local PEM files rather than modifying the system CA store;
TPM is explicitly disabled for this enrollment profile.
