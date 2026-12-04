#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "cryptography>=42",
#     "pytest>=8",
# ]
# ///
"""UIUC certificate enrollment and NetworkManager setup. See joinnow-uiuc.md."""

import argparse
import base64
import getpass
import hashlib
import io
import json
import os
import platform
import secrets
import ssl
import subprocess
import sys
import time
import uuid
import webbrowser
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen

import pytest


def authenticate(template, timeout):
    """Use the original client's supported localhost OAuth redirect flow."""
    state = str(uuid.uuid4())
    result = {}

    class Callback(BaseHTTPRequestHandler):
        def do_GET(self):
            query = parse_qs(urlsplit(self.path).query)
            if query.get("state") != [state]:
                self.send_error(400, "Invalid OAuth state")
                return
            if len(query.get("code", [])) != 1 and "error" not in query:
                self.send_error(400, "Missing authorization code")
                return
            result.update(query)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Authentication received. You can close this tab.")

        def log_message(self, *args):
            pass  # Callback URLs contain credentials: never log them.

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        server.timeout = 1
        parts = urlsplit(template.replace("%TRANSACTIONID%", state))
        query = parse_qs(parts.query, keep_blank_values=True)
        query["redirect_uri"] = [f"http://localhost:{server.server_port}/"]
        url = urlunsplit(parts._replace(query=urlencode(query, doseq=True)))
        print("Authenticate in your browser. If it does not open, visit:\n" + url)
        webbrowser.open(url)
        deadline = time.monotonic() + timeout
        while not result and time.monotonic() < deadline:
            server.handle_request()
    if not result:
        raise RuntimeError("Browser authentication timed out; no enrollment attempted.")
    if "error" in result or not result.get("code", [""])[0]:
        raise RuntimeError("Browser authentication denied or returned no code.")
    return result["code"][0]


class Connector:
    def __init__(self, url):
        if urlsplit(url).scheme != "https":
            raise ValueError("Enrollment requires HTTPS")
        self.url = url
        self.version = "1.4"

    def request(self, kind, **fields):
        request = Request(
            self.url,
            json.dumps({
                "version": self.version,
                "type": kind,
                **fields,
            }).encode(),
            {"Content-Type": "application/json"},
        )
        # The system HTTPS trust store is used, as in the original client.
        with urlopen(
            request, timeout=45, context=ssl.create_default_context()
        ) as response:
            data = json.load(response)
        accepted = ("enroll", "renew") if kind == "enroll" else (kind,)
        if data.get("type") not in accepted or "error" not in data:
            raise RuntimeError("Malformed enrollment response")
        if data["error"] != 0:
            raise RuntimeError(
                f"Enrollment error {data['error']}/{data.get('detailedError')}; "
                "authentication failed or the certificate limit may be reached."
            )
        version = data.get("version")
        if kind == "getVersion":
            # The bundled client only permits a downgrade within protocol 1.x.
            if version not in ("1.0", "1.1", "1.2", "1.3", "1.4"):
                raise RuntimeError(f"Unsupported enrollment protocol: {version}")
            self.version = version
        elif version != self.version:
            raise RuntimeError("Enrollment response protocol version mismatch")
        return data


def write_private(path, data):
    # Exclusive creation prevents accidentally replacing credentials or following symlinks.
    with os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
    ) as file:
        file.write(data)


def certificate_identity(cert):
    from cryptography import x509
    from cryptography.x509.oid import NameOID, ObjectIdentifier

    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        san = []
    for name in san:
        if isinstance(name, x509.OtherName) and name.type_id == ObjectIdentifier(
            "1.3.6.1.4.1.311.20.2.3"
        ):
            # Microsoft UPN is a DER UTF8String, sometimes using long-form length.
            value = name.value
            if len(value) >= 2 and value[0] == 0x0C:
                count = value[1] & 0x7F if value[1] & 0x80 else 0
                offset = 2 + count
                length = int.from_bytes(value[2:offset], "big") if count else value[1]
                if length and len(value) == offset + length:
                    return value[offset:].decode("utf-8")
    for name in san:
        if isinstance(name, x509.RFC822Name) and name.value:
            return name.value
    names = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    if names and names[0].value:
        return names[0].value
    raise RuntimeError("Issued certificate contains no usable EAP identity")


def validate_certificate(cert, key):
    from cryptography.hazmat.primitives import serialization

    encoding = serialization.Encoding.DER
    fmt = serialization.PublicFormat.SubjectPublicKeyInfo
    if cert.public_key().public_bytes(encoding, fmt) != key.public_key().public_bytes(
        encoding, fmt
    ):
        raise RuntimeError("Client certificate does not match the private key")
    now = datetime.now(timezone.utc)
    if not cert.not_valid_before_utc <= now < cert.not_valid_after_utc:
        raise RuntimeError("Client certificate is not currently valid")
    return certificate_identity(cert)


def enroll(config, directory, timeout, description):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=config["key_size"])
    csr = (
        x509
        .CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "anonymous")]))
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=True,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=False,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    connector = Connector(config["enrollment_url"])
    connector.request("getVersion")
    code = authenticate(config["sso_url"], timeout)
    challenge = connector.request("challengeRequest", requests=[])
    response = connector.request(
        "enroll",
        identity="",
        challenge=base64.b64encode(
            json.dumps([{"type": 0, "value": code}]).encode()
        ).decode(),
        **{"transaction-id": challenge["transaction-id"]},
        certificateRequests=[
            base64.b64encode(csr.public_bytes(serialization.Encoding.DER)).decode()
        ],
        clientCertificate=[],
        deviceAttributes={
            "clientId": str(uuid.uuid4()),
            "applicationFriendlyName": "JoinNow Python replacement",
            "applicationVersion": "1.0",
            "buildModel": "PC",
            "operatingSystem": "Linux",
            "osVersion": platform.release(),
            "osArchitecture": platform.machine(),
            "userDescription": description,
            "adapters": {"wireless": []},
        },
        configInfo=config["config_info"],
    )
    certificates = response.get("signedCertificates", [])
    if len(certificates) != 1:
        raise RuntimeError("Expected exactly one issued client certificate")
    cert = x509.load_der_x509_certificate(
        base64.b64decode(certificates[0], validate=True)
    )
    identity = validate_certificate(cert, key)
    # New filenames on every enrollment keep existing working profiles recoverable.
    stem = "client-" + secrets.token_hex(8)
    key_path, cert_path = directory / (stem + ".key"), directory / (stem + ".pem")
    write_private(
        key_path,
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )
    write_private(cert_path, cert.public_bytes(serialization.Encoding.PEM))
    return key_path, cert_path, identity


def export_pkcs12(key_path, cert_path, password, *, compatible=False):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.serialization import pkcs12

    if not password:
        raise ValueError("PKCS#12 export requires a nonempty password")
    key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    identity = validate_certificate(cert, key)
    encryption = serialization.BestAvailableEncryption(password)
    if compatible:
        encryption = (
            serialization.PrivateFormat.PKCS12.encryption_builder()
            .kdf_rounds(50_000)
            .key_cert_algorithm(pkcs12.PBES.PBESv1SHA1And3KeyTripleDESCBC)
            .hmac_hash(hashes.SHA1())
            .build(password)
        )
    data = pkcs12.serialize_key_and_certificates(
        name=identity.encode("utf-8"),
        key=key,
        cert=cert,
        cas=None,
        encryption_algorithm=encryption,
    )
    path = Path.cwd() / cert_path.with_suffix(".p12").name
    write_private(path, data)
    return path


def nmcli(*args):
    return subprocess.run(
        ["nmcli", "--wait", "45", *args],
        check=True,
        text=True,
        capture_output=True,
        timeout=60,
    ).stdout.strip()


def install_networks(config, directory, key_path, cert_path, identity):
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    bundle = b""
    for item in config["ca_certificates"]:
        der = base64.b64decode(item["der"], validate=True)
        if hashlib.sha1(der).hexdigest().lower() != item["sha1"].lower():
            raise RuntimeError("Bundled CA fingerprint mismatch: " + item["alias"])
        bundle += x509.load_der_x509_certificate(der).public_bytes(
            serialization.Encoding.PEM
        )
    ca_path = directory / ("radius-ca-" + secrets.token_hex(8) + ".pem")
    write_private(ca_path, bundle)
    connections = []
    for network in config["networks"]:
        connection_uuid = str(uuid.uuid4())
        nmcli(
            "connection",
            "add",
            "type",
            "wifi",
            "ifname",
            "*",
            "con-name",
            network["ssid"] + " (JoinNow Python)",
            "ssid",
            network["ssid"],
            "connection.uuid",
            connection_uuid,
            "connection.permissions",
            "user:" + getpass.getuser(),
            "connection.autoconnect",
            "yes" if network["autoconnect"] else "no",
            "connection.autoconnect-priority",
            str(network["priority"]),
            "802-11-wireless-security.key-mgmt",
            "wpa-eap",
            "802-11-wireless-security.proto",
            "rsn",
            "802-11-wireless-security.pairwise",
            "ccmp",
            "802-11-wireless-security.group",
            "ccmp",
            "802-11-wireless-security.pmf",
            "2",
            "802-1x.eap",
            "tls",
            "802-1x.identity",
            identity,
            "802-1x.ca-cert",
            str(ca_path),
            "802-1x.system-ca-certs",
            "no",
            "802-1x.domain-suffix-match",
            network["server_name"],
            "802-1x.client-cert",
            str(cert_path),
            "802-1x.private-key",
            str(key_path),
            # NM otherwise requests a password even for our unencrypted PEM key.
            "802-1x.private-key-password-flags",
            "4",  # NM_SETTING_SECRET_FLAG_NOT_REQUIRED
            "ipv4.method",
            "auto",
            "ipv6.method",
            "auto",
        )
        connections.append(connection_uuid)
        print(f"Created {network['ssid']} profile: {connection_uuid}")
    return connections


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--test",
        action="store_true",
        help="Run the embedded offline pytest suite and exit",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--apply", action="store_true", help="Enroll and change NetworkManager settings"
    )
    mode.add_argument(
        "--enroll-only",
        action="store_true",
        help="Save certificate credentials without changing NetworkManager settings",
    )
    parser.add_argument(
        "--no-connect",
        action="store_true",
        help="Configure without explicitly activating Wi-Fi",
    )
    parser.add_argument(
        "--reuse",
        nargs=2,
        metavar=("KEY", "CERT"),
        help="Reuse a matching PEM key/certificate; no SSO or enrollment",
    )
    parser.add_argument(
        "--pkcs12",
        action="store_true",
        help="Also save an encrypted .p12 in the current directory; prompt for a password",
    )
    parser.add_argument(
        "--pkcs12-compatible",
        action="store_true",
        help="Export .p12 using legacy SHA-1/3DES protection for older importers; implies --pkcs12",
    )
    parser.add_argument(
        "--auth-timeout",
        type=int,
        default=300,
        help="Browser authentication timeout in seconds",
    )
    parser.add_argument(
        "--description", default="", help="Device description sent with enrollment"
    )
    parser.add_argument(
        "--directory", type=Path, default=Path.home() / ".local/share/joinnow-uiuc"
    )
    args = parser.parse_args(argv)
    args.pkcs12 = args.pkcs12 or args.pkcs12_compatible
    if args.enroll_only and args.no_connect:
        parser.error("--no-connect applies only to Wi-Fi setup, not --enroll-only")
    if args.test:
        script = Path(__file__).resolve()
        # Keep unrelated parent pytest configuration and caches out of this standalone suite.
        return int(
            pytest.main([
                str(script),
                "-v",
                "-c",
                os.devnull,
                "--rootdir",
                str(script.parent),
                "-p",
                "no:cacheprovider",
            ])
        )
    config = json.loads(Path(__file__).with_suffix(".json").read_text())
    if args.enroll_only:
        print("UIUC EAP-TLS: credentials only; NetworkManager will not be accessed.")
    else:
        print("UIUC EAP-TLS: IllinoisNet (automatic), eduroam (manual).")
    print(
        "RADIUS validation: embedded CA bundle + wireless.illinois.edu domain suffix."
    )
    print("Existing profiles will not be deleted; cloud reporting is omitted.")
    if not (args.apply or args.enroll_only):
        print(
            "Plan only. Use --apply to enroll/configure or --enroll-only to save credentials; "
            "--no-connect skips explicit activation."
        )
        return 0
    if os.geteuid() == 0:
        parser.error("Run as your regular desktop user, not root or sudo.")
    if args.auth_timeout <= 0:
        parser.error("--auth-timeout must be positive")
    directory = args.directory.expanduser().resolve()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077:
        raise RuntimeError("Credential directory must be owned by you with mode 0700")
    print(
        "Private key will be unencrypted on disk, protected by Unix file permissions (0600)."
    )
    export_password = None
    if args.pkcs12:
        export_password = getpass.getpass("PKCS#12 export password: ")
        confirmation = getpass.getpass("Confirm PKCS#12 export password: ")
        if not export_password or export_password != confirmation:
            parser.error("PKCS#12 passwords must be nonempty and match")
        export_password = export_password.encode("utf-8")
    if args.reuse:
        from cryptography import x509
        from cryptography.hazmat.primitives import serialization

        original_key, original_cert = [
            Path(p).expanduser().resolve() for p in args.reuse
        ]
        key = serialization.load_pem_private_key(
            original_key.read_bytes(), password=None
        )
        cert = x509.load_pem_x509_certificate(original_cert.read_bytes())
        identity = validate_certificate(cert, key)
        stem = "client-" + secrets.token_hex(8)
        key_path, cert_path = directory / (stem + ".key"), directory / (stem + ".pem")
        write_private(
            key_path,
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            ),
        )
        write_private(cert_path, cert.public_bytes(serialization.Encoding.PEM))
    else:
        key_path, cert_path, identity = enroll(
            config, directory, args.auth_timeout, args.description
        )
    print(f"Client certificate saved: {cert_path}\nPrivate key saved: {key_path}")
    if args.pkcs12:
        if args.pkcs12_compatible:
            print("Warning: PKCS#12 compatibility export uses weaker legacy SHA-1/3DES protection.")
        p12_path = export_pkcs12(
            key_path, cert_path, export_password, compatible=args.pkcs12_compatible
        )
        print(f"Encrypted PKCS#12 saved: {p12_path}")
    if args.enroll_only:
        print(f"Certificate identity: {identity}")
        print("Done. Credentials saved; no NetworkManager settings changed.")
        return 0
    connections = install_networks(config, directory, key_path, cert_path, identity)
    if not args.no_connect:
        nmcli("radio", "wifi", "on")
        nmcli("connection", "up", "uuid", connections[0])
        print("IllinoisNet activated.")
    print("Done. Keep the credential directory: NetworkManager references these files.")
    return 0


# Offline tests: no installer execution, network, browser, or NetworkManager changes.


@pytest.fixture
def test_config():
    return json.loads(Path(__file__).with_suffix(".json").read_text())


@pytest.fixture
def client_key():
    from cryptography.hazmat.primitives.asymmetric import rsa

    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def client_certificate(client_key):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.x509.oid import NameOID

    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "fallback")])
    now = datetime.now(timezone.utc)
    return (
        x509
        .CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(client_key.public_key())
        .serial_number(1)
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.RFC822Name("user@illinois.edu")]), False
        )
        .sign(client_key, hashes.SHA256())
    )


@pytest.mark.parametrize("args", [[], ["--pkcs12"], ["--pkcs12-compatible"]])
def test_plan_has_no_side_effects(monkeypatch, capsys, args):
    enroll_mock, nmcli_mock, password_mock = Mock(), Mock(), Mock()
    monkeypatch.setattr(sys.modules[__name__], "enroll", enroll_mock)
    monkeypatch.setattr(sys.modules[__name__], "nmcli", nmcli_mock)
    monkeypatch.setattr(getpass, "getpass", password_mock)
    assert main(args) == 0
    assert "Plan only" in capsys.readouterr().out
    enroll_mock.assert_not_called()
    nmcli_mock.assert_not_called()
    password_mock.assert_not_called()


@pytest.mark.parametrize("reuse", [False, True])
@pytest.mark.parametrize("package", [
    (), ("--pkcs12",), ("--pkcs12-compatible",), ("--pkcs12", "--pkcs12-compatible"),
])
def test_enroll_only_saves_credentials_without_networkmanager(
    monkeypatch, tmp_path, capsys, client_key, client_certificate, reuse, package
):
    from cryptography.hazmat.primitives import serialization

    module = sys.modules[__name__]
    output_directory = tmp_path / "exports"
    output_directory.mkdir()
    monkeypatch.chdir(output_directory)
    directory = tmp_path / "credentials"
    key_path, cert_path = tmp_path / "client.key", tmp_path / "client.pem"
    key_path.write_bytes(client_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    cert_path.write_bytes(client_certificate.public_bytes(serialization.Encoding.PEM))
    enroll_mock = Mock(return_value=(key_path, cert_path, "user@illinois.edu"))
    install_mock, nmcli_mock = Mock(), Mock()
    monkeypatch.setattr(module, "enroll", enroll_mock)
    monkeypatch.setattr(module, "install_networks", install_mock)
    monkeypatch.setattr(module, "nmcli", nmcli_mock)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    password_mock = Mock(return_value="test-export-password")
    monkeypatch.setattr(getpass, "getpass", password_mock)
    args = ["--enroll-only", "--directory", str(directory)]
    args += list(package)
    if reuse:
        args += ["--reuse", str(key_path), str(cert_path)]
    assert main(args) == 0
    output = capsys.readouterr().out
    assert "Certificate identity: user@illinois.edu" in output
    assert "no NetworkManager settings changed" in output
    assert "IllinoisNet (automatic)" not in output
    assert directory.stat().st_mode & 0o777 == 0o700
    if reuse:
        enroll_mock.assert_not_called()
        saved_key, = directory.glob("*.key")
        saved_cert, = directory.glob("*.pem")
        assert saved_key.read_bytes() == key_path.read_bytes()
        assert saved_cert.read_bytes() == cert_path.read_bytes()
        assert saved_key.stat().st_mode & 0o777 == 0o600
        assert saved_cert.stat().st_mode & 0o777 == 0o600
    else:
        enroll_mock.assert_called_once()
        assert enroll_mock.call_args.args[1] == directory
    if package:
        from cryptography.hazmat.primitives.serialization import pkcs12

        packaged_cert = saved_cert if reuse else cert_path
        p12_path = output_directory / packaged_cert.with_suffix(".p12").name
        assert not packaged_cert.with_suffix(".p12").exists()
        assert p12_path.stat().st_mode & 0o777 == 0o600
        data = p12_path.read_bytes()
        # OID 1.2.840.113549.1.12.1.3 identifies SHA-1/3DES PKCS#12 PBE.
        legacy_pbe_oid = bytes.fromhex("060a2a864886f70d010c0103")
        compatible = "--pkcs12-compatible" in package
        assert (legacy_pbe_oid in data) == compatible
        assert ("weaker legacy" in output) == compatible
        loaded_key, loaded_cert, cas = pkcs12.load_key_and_certificates(
            data, b"test-export-password"
        )
        assert loaded_key.private_numbers() == client_key.private_numbers()
        assert loaded_cert == client_certificate
        assert not cas
        with pytest.raises(ValueError):
            pkcs12.load_key_and_certificates(data, b"wrong-password")
        with pytest.raises(FileExistsError):
            export_pkcs12(key_path, packaged_cert, b"test-export-password")
        assert p12_path.read_bytes() == data
        assert "Encrypted PKCS#12 saved:" in output
        assert "test-export-password" not in output
        assert password_mock.call_count == 2
    else:
        password_mock.assert_not_called()
        assert not list(tmp_path.rglob("*.p12"))
    install_mock.assert_not_called()
    nmcli_mock.assert_not_called()


@pytest.mark.parametrize("passwords", [("", ""), ("one", "two")])
@pytest.mark.parametrize("option", ["--pkcs12", "--pkcs12-compatible"])
def test_pkcs12_rejects_invalid_password_before_enrollment(monkeypatch, tmp_path, passwords, option):
    enroll_mock = Mock()
    monkeypatch.setattr(sys.modules[__name__], "enroll", enroll_mock)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(getpass, "getpass", Mock(side_effect=passwords))
    with pytest.raises(SystemExit) as error:
        main(["--enroll-only", option, "--directory", str(tmp_path / "credentials")])
    assert error.value.code == 2
    enroll_mock.assert_not_called()
    assert not list(tmp_path.rglob("client-*"))


@pytest.mark.parametrize("option", ["--apply", "--no-connect"])
def test_enroll_only_rejects_conflicting_options(monkeypatch, option):
    enroll_mock = Mock()
    monkeypatch.setattr(sys.modules[__name__], "enroll", enroll_mock)
    with pytest.raises(SystemExit) as error:
        main(["--enroll-only", option])
    assert error.value.code == 2
    enroll_mock.assert_not_called()


def test_exclusive_private_file(tmp_path):
    path = tmp_path / "key"
    write_private(path, b"secret")
    assert path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        write_private(path, b"replacement")
    assert path.read_bytes() == b"secret"


def test_certificate_identity_and_key_matching(client_key, client_certificate):
    from cryptography.hazmat.primitives.asymmetric import rsa

    assert validate_certificate(client_certificate, client_key) == "user@illinois.edu"
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(RuntimeError, match="does not match"):
        validate_certificate(client_certificate, other)


def test_connector_protocol(monkeypatch, test_config):
    responses = [
        {"type": "getVersion", "version": "1.3", "error": 0},
        {
            "type": "challengeRequest",
            "version": "1.3",
            "error": 0,
            "transaction-id": "transaction",
            "challenges": {},
        },
    ]

    def respond(request, **kwargs):
        assert request.full_url == test_config["enrollment_url"]
        assert json.loads(request.data)["version"] == (
            "1.4" if len(responses) == 2 else "1.3"
        )
        assert kwargs["timeout"] == 45
        return io.BytesIO(json.dumps(responses.pop(0)).encode())

    monkeypatch.setattr(sys.modules[__name__], "urlopen", respond)
    connector = Connector(test_config["enrollment_url"])
    connector.request("getVersion")
    connector.request("challengeRequest", requests=[])
    assert connector.version == "1.3"
    assert not responses


@pytest.mark.parametrize(
    "response",
    [
        {"type": "wrong", "version": "1.4", "error": 0},
        {"type": "enroll", "version": "1.4", "error": 2, "detailedError": 10},
        {"type": "enroll", "version": "9.0", "error": 0},
    ],
    ids=["unexpected-type", "server-error", "version-mismatch"],
)
def test_connector_rejects_errors_and_unexpected_types(
    monkeypatch, test_config, response
):
    monkeypatch.setattr(
        sys.modules[__name__],
        "urlopen",
        Mock(return_value=io.BytesIO(json.dumps(response).encode())),
    )
    with pytest.raises(RuntimeError):
        Connector(test_config["enrollment_url"]).request("enroll")


def test_enrollment_wire_format_and_saved_credentials(
    monkeypatch, tmp_path, test_config, client_key
):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.x509.oid import NameOID

    def respond(connector, kind, **fields):
        if kind == "getVersion":
            return {}
        if kind == "challengeRequest":
            assert fields == {"requests": []}
            return {"transaction-id": "tx"}
        assert kind == "enroll"
        assert fields["transaction-id"] == "tx"
        assert json.loads(base64.b64decode(fields["challenge"])) == [
            {"type": 0, "value": "one-time-code"},
        ]
        assert fields["clientCertificate"] == []
        csr = x509.load_der_x509_csr(base64.b64decode(fields["certificateRequests"][0]))
        assert csr.is_signature_valid
        assert (
            csr.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
            == "anonymous"
        )
        usage = csr.extensions.get_extension_for_class(x509.KeyUsage).value
        assert usage.digital_signature and usage.content_commitment
        # The fake CA signs the generated CSR's public key; no external enrollment occurs.
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "user@illinois.edu")])
        now = datetime.now(timezone.utc)
        cert = (
            x509
            .CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(csr.public_key())
            .serial_number(2)
            .not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(days=1))
            .sign(client_key, hashes.SHA256())
        )
        return {
            "signedCertificates": [
                base64.b64encode(cert.public_bytes(serialization.Encoding.DER)).decode()
            ]
        }

    monkeypatch.setattr(
        sys.modules[__name__], "authenticate", Mock(return_value="one-time-code")
    )
    monkeypatch.setattr(Connector, "request", respond)
    key, cert, identity = enroll(test_config, tmp_path, 30, "test")
    assert key.exists() and cert.exists()
    assert identity == "user@illinois.edu"


def test_network_settings_and_bundled_ca_fingerprints(
    monkeypatch, tmp_path, test_config
):
    from cryptography import x509

    nmcli_mock = Mock()
    monkeypatch.setattr(sys.modules[__name__], "nmcli", nmcli_mock)
    connections = install_networks(
        test_config, tmp_path, Path("/key"), Path("/cert"), "user@illinois.edu"
    )
    assert len(connections) == 2
    assert nmcli_mock.call_count == 2
    for index, call in enumerate(nmcli_mock.call_args_list):
        args = call.args
        assert args[:4] == ("connection", "add", "type", "wifi")
        for option, value in {
            "802-1x.eap": "tls",
            "802-1x.domain-suffix-match": "wireless.illinois.edu",
            "802-1x.system-ca-certs": "no",
            "802-1x.identity": "user@illinois.edu",
            "802-1x.private-key-password-flags": "4",
            "connection.autoconnect": "no" if index else "yes",
            "802-11-wireless-security.proto": "rsn",
            "802-11-wireless-security.pairwise": "ccmp",
        }.items():
            assert args[args.index(option) + 1] == value
    bundle = next(tmp_path.glob("radius-ca-*.pem")).read_bytes()
    assert len(x509.load_pem_x509_certificates(bundle)) == 5


@pytest.mark.parametrize("password_flags,needs_password", [(0, True), (4, False)])
def test_libnm_unencrypted_key_password_requirement(
    tmp_path, client_key, client_certificate, password_flags, needs_password
):
    """Check libnm's actual secret requirements without a daemon or activation."""
    import ctypes as C
    from ctypes.util import find_library
    from cryptography.hazmat.primitives import serialization

    libraries = [find_library(name) for name in ("nm", "glib-2.0", "gobject-2.0")]
    if not all(libraries):
        pytest.skip("NetworkManager/GLib libraries unavailable")
    nm, glib, gobject = [C.CDLL(name) for name in libraries]

    def bind(library, name, arguments, result):
        function = getattr(library, name)
        function.argtypes = arguments
        function.restype = result
        return function

    keyfile_new = bind(glib, "g_key_file_new", [], C.c_void_p)
    keyfile_load = bind(glib, "g_key_file_load_from_data",
                        [C.c_void_p, C.c_char_p, C.c_size_t, C.c_int, C.c_void_p], C.c_int)
    keyfile_free = bind(glib, "g_key_file_free", [C.c_void_p], None)
    read = bind(nm, "nm_keyfile_read",
                [C.c_void_p, C.c_char_p, C.c_int, C.c_void_p, C.c_void_p, C.c_void_p], C.c_void_p)
    need_secrets = bind(nm, "nm_connection_need_secrets",
                        [C.c_void_p, C.c_void_p], C.c_char_p)
    unref = bind(gobject, "g_object_unref", [C.c_void_p], None)
    key_path, cert_path = tmp_path / "client.key", tmp_path / "client.pem"
    write_private(key_path, client_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    write_private(cert_path, client_certificate.public_bytes(serialization.Encoding.PEM))
    data = f"""[connection]
id=offline-secret-check
uuid=96bdefc8-4536-43cd-8fe6-6708166bbb94
type=wifi
[wifi]
ssid=IllinoisNet
[wifi-security]
key-mgmt=wpa-eap
[802-1x]
eap=tls;
identity=user@illinois.edu
client-cert={cert_path}
private-key={key_path}
private-key-password-flags={password_flags}
""".encode()
    keyfile = keyfile_new()
    connection = None
    try:
        assert keyfile_load(keyfile, data, len(data), 0, None)
        connection = read(keyfile, b"/", 0, None, None, None)
        assert connection
        assert need_secrets(connection, None) == (b"802-1x" if needs_password else None)
    finally:
        if connection:
            unref(connection)
        keyfile_free(keyfile)


def test_callback_checks_state_and_does_not_log_codes(monkeypatch, capsys, test_config):
    # Exercise the actual callback handler without binding a network socket.
    class FakeServer:
        server_port = 12345

        def __init__(self, address, handler):
            self.handler = handler

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def handle_request(self):
            callback = object.__new__(self.handler)
            callback.wfile = io.BytesIO()
            callback.send_response = Mock()
            callback.send_header = Mock()
            callback.end_headers = Mock()
            callback.send_error = Mock()
            callback.path = "/?state=wrong&code=bad"
            callback.do_GET()
            callback.send_error.assert_called_once()
            callback.path = "/?state=fixed-state&code=good"
            callback.do_GET()

    monkeypatch.setattr(sys.modules[__name__], "HTTPServer", FakeServer)
    monkeypatch.setattr(uuid, "uuid4", lambda: "fixed-state")
    browser = Mock()
    monkeypatch.setattr(webbrowser, "open", browser)
    assert authenticate(test_config["sso_url"], 10) == "good"
    assert "redirect_uri=http%3A%2F%2Flocalhost%3A12345%2F" in browser.call_args.args[0]
    output = capsys.readouterr()
    assert "code=good" not in output.out + output.err
    assert "code=bad" not in output.out + output.err


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit("Cancelled.")
    except subprocess.CalledProcessError as error:
        sys.exit("NetworkManager failed: " + error.stderr.strip())
    except Exception as error:
        sys.exit(f"{type(error).__name__}: {error}")
