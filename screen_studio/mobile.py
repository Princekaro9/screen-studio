"""Serveur local HTTPS et récepteur WebRTC pour la caméra mobile."""

from __future__ import annotations

import asyncio
import io
import ipaddress
import logging
import plistlib
import secrets
import socket
import ssl
import threading
import time
from pathlib import Path
from typing import Callable
import uuid

import uvicorn
from aiortc import RTCPeerConnection, RTCSessionDescription
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse
from PySide6.QtCore import QObject, Signal
from PySide6.QtCore import QUrl, Qt
from PySide6.QtGui import QDesktopServices, QImage, QPixmap
from PySide6.QtWidgets import QApplication, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QFrame, QTabWidget, QWidget

from screen_studio.config import app_data_dir

LOG = logging.getLogger(__name__)
TOKEN_LIFETIME = 30 * 60

MOBILE_PAGE = r"""<!doctype html>
<html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="light"><title>SCREEN STUDIO</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f6f5f9;color:#282536;font:16px system-ui,-apple-system,'Segoe UI',sans-serif}.wrap{max-width:540px;margin:auto;padding:24px 18px 40px}.brand{font-size:12px;letter-spacing:2px;color:#7058c8;font-weight:700;margin:4px 0 24px}h1{font-size:24px;margin:0 0 8px}.sub{color:#6d687c;font-size:14px;margin:0 0 22px}.card{background:#fff;border:1px solid #e4e1ec;border-radius:7px;padding:18px;margin:14px 0}.preview{width:100%;aspect-ratio:4/3;background:#eeecf3;border-radius:5px;object-fit:cover}.row{display:flex;gap:10px;align-items:center;margin:14px 0}.row label{flex:1;color:#4f4a60;font-size:14px}select,button{font:inherit;border-radius:5px;padding:12px;background:#fff;color:#282536;border:1px solid #dcd8e8}select{width:58%}button{width:100%;background:#7058c8;color:#fff;font-weight:700;border:0;margin-top:8px}button.secondary{background:#f1eff6;color:#352b5c;border:1px solid #dcd8e8}button:disabled{opacity:.55}.check{width:auto;accent-color:#7058c8}.status{color:#554b79;font-size:14px;min-height:22px;margin-top:12px}.tiny{font-size:12px;color:#6d687c;line-height:1.5}.error{color:#a33243}
</style></head><body><main class="wrap"><div class="brand">SCREEN STUDIO</div><h1>Caméra du téléphone</h1><p class="sub">La transmission reste sur votre réseau local. Autorisez explicitement les périphériques à utiliser.</p>
<section class="card"><video id="preview" class="preview" autoplay playsinline muted></video>
<div class="row"><label for="camera">Caméra</label><select id="camera"><option value="">Caméra par défaut</option></select></div>
<div class="row"><label for="size">Résolution</label><select id="size"><option value="640x480">480p</option><option value="1280x720" selected>720p</option><option value="1920x1080">1080p</option></select></div>
<div class="row"><label for="fps">Fréquence d’images</label><select id="fps"><option>24</option><option selected>30</option><option>60</option></select></div>
<div class="row"><label for="mic">Transmettre le microphone</label><input id="mic" class="check" type="checkbox"></div>
<button id="start">Autoriser et connecter</button><button id="switch" class="secondary" hidden>Changer de caméra</button>
<div id="status" class="status" role="status">Aucune caméra ni aucun microphone n’est actif.</div></section>
<p class="tiny">Pour arrêter le partage, appuyez sur Arrêter ci-dessous ou fermez cette page. Le navigateur peut demander à nouveau l’autorisation lors d’une reconnexion.</p>
<button id="stop" class="secondary" hidden>Arrêter le partage</button></main>
<script>
const token=new URLSearchParams(location.search).get('token');
const statusEl=document.getElementById('status'), preview=document.getElementById('preview'), camera=document.getElementById('camera');
let stream=null, pc=null, senders=[], reconnectTimer=null, busy=false, stopped=false;
function status(text,error=false){statusEl.textContent=text;statusEl.className='status'+(error?' error':'')}
async function loadCameras(){const previous=camera.value;camera.innerHTML='';for(const d of await navigator.mediaDevices.enumerateDevices()){if(d.kind==='videoinput'){const option=document.createElement('option');option.value=d.deviceId;option.textContent=d.label||`Caméra ${camera.length+1}`;camera.append(option)}}if(previous)camera.value=previous;document.getElementById('switch').hidden=camera.length<2}
async function acquire(videoOnly=false){const [w,h]=document.getElementById('size').value.split('x').map(Number);const fps=Number(document.getElementById('fps').value);const video={width:{ideal:w},height:{ideal:h},frameRate:{ideal:fps,max:fps}};if(camera.value)video.deviceId={exact:camera.value};else video.facingMode={ideal:'environment'};return navigator.mediaDevices.getUserMedia({video,audio:videoOnly?false:document.getElementById('mic').checked})}
async function negotiate(){if(!stream)throw new Error('La caméra n’est pas prête.');pc=new RTCPeerConnection({iceServers:[]});const current=pc;senders=stream.getTracks().map(track=>current.addTrack(track,stream));current.onconnectionstatechange=()=>{if(current!==pc)return;if(current.connectionState==='connected'){status('Téléphone connecté au studio.');document.getElementById('stop').hidden=false;document.getElementById('start').hidden=true}else if(['failed','disconnected','closed'].includes(current.connectionState)&&!stopped){status('Connexion interrompue. Tentative de reconnexion…');if(!busy&&!reconnectTimer)reconnectTimer=setTimeout(()=>{reconnectTimer=null;connect(true)},1800)}};
const offer=await current.createOffer();await current.setLocalDescription(offer);if(current.iceGatheringState!=='complete')await new Promise(resolve=>{const done=()=>{if(current.iceGatheringState==='complete'){current.removeEventListener('icegatheringstatechange',done);resolve()}};current.addEventListener('icegatheringstatechange',done);setTimeout(resolve,8000)});
const response=await fetch('/api/offer?token='+encodeURIComponent(token),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({sdp:current.localDescription.sdp,type:current.localDescription.type})});if(!response.ok)throw new Error((await response.json()).detail||'Connexion refusée.');await current.setRemoteDescription(await response.json());}
async function connect(retry=false){if(busy||stopped)return;busy=true;document.getElementById('start').disabled=true;status(retry?'Reconnexion…':'Demande d’accès à la caméra et au microphone…');try{if(!stream){stream=await acquire();preview.srcObject=stream;await loadCameras()}if(pc)pc.close();await negotiate()}catch(e){status(e.message||'Connexion impossible.',true);if(retry&&!stopped)reconnectTimer=setTimeout(()=>{reconnectTimer=null;connect(true)},3000)}finally{busy=false;document.getElementById('start').disabled=false}}
document.getElementById('start').onclick=()=>{stopped=false;connect(false)};
camera.onchange=async()=>{try{const next=await acquire(true);const track=next.getVideoTracks()[0];const sender=senders.find(s=>s.track&&s.track.kind==='video');if(sender)await sender.replaceTrack(track);const old=stream.getVideoTracks();old.forEach(t=>{t.stop();stream.removeTrack(t)});stream.addTrack(track);preview.srcObject=stream;await loadCameras()}catch(e){status(e.message,true)}};
document.getElementById('switch').onclick=async()=>{if(camera.length<2)return;camera.selectedIndex=(camera.selectedIndex+1)%camera.length;camera.dispatchEvent(new Event('change'))};
document.getElementById('mic').onchange=async()=>{if(stream){const track=stream.getAudioTracks()[0];if(track)track.enabled=document.getElementById('mic').checked;else if(document.getElementById('mic').checked){try{const audio=await navigator.mediaDevices.getUserMedia({audio:true,video:false});stream.addTrack(audio.getAudioTracks()[0]);await connect(true)}catch(e){document.getElementById('mic').checked=false;status('Microphone permission was denied.',true)}}}};
document.getElementById('stop').onclick=()=>{stopped=true;if(reconnectTimer)clearTimeout(reconnectTimer);if(pc)pc.close();if(stream)stream.getTracks().forEach(t=>t.stop());preview.srcObject=null;status('Partage arrêté. Vous pouvez fermer cette page.');document.getElementById('stop').hidden=true;document.getElementById('start').hidden=false};
window.addEventListener('pagehide',()=>{if(pc)pc.close();if(stream)stream.getTracks().forEach(t=>t.stop())});
if(!token)status('Lien incomplet. Scannez à nouveau le QR code.',true);
</script></body></html>"""


class FrameBridge(QObject):
    """Transmet quelques images décompressées vers l'interface Qt."""

    frame_received = Signal(QImage)
    audio_received = Signal(bytes)
    phone_connected = Signal(bool)


def local_ipv4_addresses() -> list[str]:
    addresses: set[str] = set()
    preferred = ""
    # Une connexion UDP fixe seulement la route choisie par Windows; aucun paquet n'est envoyé.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route_probe:
            route_probe.connect(("192.0.2.1", 9))
            preferred = route_probe.getsockname()[0]
    except OSError:
        pass
    try:
        for item in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            address = item[4][0]
            parsed = ipaddress.ip_address(address)
            if parsed.is_private and not parsed.is_loopback and not parsed.is_link_local:
                addresses.add(address)
    except OSError:
        pass
    ordered = sorted(addresses)
    if preferred in addresses:
        ordered.remove(preferred)
        ordered.insert(0, preferred)
    return ordered


def _certificate_paths(host_ip: str) -> tuple[Path, Path, Path]:
    folder = app_data_dir() / "certificates"
    folder.mkdir(parents=True, exist_ok=True)
    ca_cert_path, ca_key_path = folder / "screen-studio-root-ca.crt", folder / "screen-studio-root-ca.key"
    cert_path, key_path = folder / "screen-studio-server.crt", folder / "screen-studio-server.key"
    regenerate_ca = not ca_cert_path.exists() or not ca_key_path.exists()
    if not regenerate_ca:
        try:
            existing_ca = x509.load_pem_x509_certificate(ca_cert_path.read_bytes())
            existing_ca.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier)
        except (OSError, ValueError, x509.ExtensionNotFound):
            regenerate_ca = True
    if regenerate_ca:
        ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "SCREEN STUDIO Local CA")])
        ca_cert = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name)
                   .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(datetime_utc(-1)).not_valid_after(datetime_utc(3650))
                   .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                   .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
                   .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
                   .add_extension(x509.KeyUsage(digital_signature=True, key_encipherment=False,
                                                key_cert_sign=True, key_agreement=False,
                                                content_commitment=False, data_encipherment=False,
                                                encipher_only=False, decipher_only=False, crl_sign=True), critical=True)
                   .sign(ca_key, hashes.SHA256()))
        ca_key_path.write_bytes(ca_key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        ca_cert_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    ca_key = serialization.load_pem_private_key(ca_key_path.read_bytes(), password=None)
    ca_cert = x509.load_pem_x509_certificate(ca_cert_path.read_bytes())
    ca_fingerprint = ca_cert.fingerprint(hashes.SHA256()).hex()
    profile_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, ca_fingerprint)).upper()
    profile = {
        "PayloadContent": [{
            "PayloadType": "com.apple.security.root",
            "PayloadVersion": 1,
            "PayloadIdentifier": "com.screenstudio.local-root-ca",
            "PayloadUUID": profile_uuid,
            "PayloadDisplayName": "SCREEN STUDIO - certificat local",
            "PayloadDescription": "Certificat utilisé pour la liaison locale avec SCREEN STUDIO.",
            "PayloadCertificateFileName": "screen-studio-root-ca.cer",
            "PayloadContent": ca_cert.public_bytes(serialization.Encoding.DER),
        }],
        "PayloadDisplayName": "SCREEN STUDIO - certificat local",
        "PayloadIdentifier": "com.screenstudio.local-ca-profile",
        "PayloadOrganization": "SCREEN STUDIO",
        "PayloadRemovalDisallowed": False,
        "PayloadType": "Configuration",
        "PayloadUUID": profile_uuid,
        "PayloadVersion": 1,
    }
    profile_path = folder / "screen-studio-root-ca.mobileconfig"
    profile_path.write_bytes(plistlib.dumps(profile, fmt=plistlib.FMT_XML, sort_keys=False))
    regenerate = regenerate_ca
    if not regenerate:
        if not cert_path.exists() or not key_path.exists():
            regenerate = True
        else:
            try:
                current = x509.load_pem_x509_certificate(cert_path.read_bytes())
                sans = current.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
                regenerate = ipaddress.ip_address(host_ip) not in sans.get_values_for_type(x509.IPAddress)
            except (ValueError, x509.ExtensionNotFound):
                regenerate = True
    if regenerate:
        server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host_ip)])
        certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(ca_cert.subject)
            .public_key(server_key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(datetime_utc(-1)).not_valid_after(datetime_utc(365))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(host_ip)),
                                                         x509.DNSName("localhost")]), critical=False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
        cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
        key_path.write_bytes(server_key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return cert_path, key_path, ca_cert_path


def datetime_utc(days_offset: int):
    from datetime import datetime, timedelta, timezone
    return datetime.now(timezone.utc) + timedelta(days=days_offset)


class MobileServer(QObject):
    """Serveur de signalisation HTTPS lié à une seule adresse LAN IPv4."""

    status_changed = Signal(str)

    def __init__(self, bridge: FrameBridge, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.bridge = bridge
        self.thread: threading.Thread | None = None
        self.server: uvicorn.Server | None = None
        self.host_ip = ""
        self.port = 0
        self.url = ""
        self.ca_path = ""
        self.token = ""

    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        addresses = local_ipv4_addresses()
        if not addresses:
            self.status_changed.emit("Aucune adresse réseau locale IPv4 n’a été trouvée.")
            return
        self.host_ip = addresses[0]
        try:
            cert_path, key_path, ca_path = _certificate_paths(self.host_ip)
        except Exception as exc:
            LOG.exception("Création du certificat local impossible")
            self.status_changed.emit(f"Création du certificat HTTPS impossible : {exc}")
            return
        self.ca_path = str(ca_path)
        self.token = secrets.token_urlsafe(32)
        self.port = self._free_port(self.host_ip)
        self.url = f"https://{self.host_ip}:{self.port}/mobile?token={self.token}"
        app = self._build_app()
        config = uvicorn.Config(app, host=self.host_ip, port=self.port, log_level="warning",
                                ssl_certfile=str(cert_path), ssl_keyfile=str(key_path), access_log=False)
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, name="KaroMobileServer", daemon=True)
        self.thread.start()
        threading.Thread(target=self._report_startup, name="KaroMobileServerStatus", daemon=True).start()

    def _report_startup(self) -> None:
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            if self.server and self.server.started:
                self.status_changed.emit("Serveur local HTTPS démarré")
                return
            if not self.thread or not self.thread.is_alive():
                break
            time.sleep(0.05)
        self.status_changed.emit("Le serveur HTTPS local n’a pas pu démarrer. Vérifiez le journal de l’application.")

    @staticmethod
    def _free_port(host_ip: str) -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((host_ip, 0))
            return sock.getsockname()[1]

    def _build_app(self) -> FastAPI:
        api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        peers: set[RTCPeerConnection] = set()
        expires = time.time() + TOKEN_LIFETIME

        def authorize(candidate: str) -> None:
            if time.time() > expires or not secrets.compare_digest(candidate, self.token):
                raise HTTPException(status_code=403, detail="Lien expiré ou invalide. Génénérez un nouveau QR code.")

        @api.middleware("http")
        async def security_headers(request, call_next):
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["Permissions-Policy"] = "camera=(self), microphone=(self)"
            return response

        @api.get("/mobile", response_class=HTMLResponse)
        async def mobile_page(token: str = Query(...)):
            authorize(token)
            return HTMLResponse(MOBILE_PAGE)

        @api.post("/api/offer")
        async def receive_offer(body: dict, token: str = Query(...)):
            authorize(token)
            if not isinstance(body.get("sdp"), str) or body.get("type") != "offer":
                raise HTTPException(status_code=400, detail="Offre WebRTC invalide.")
            for previous in list(peers):
                await previous.close()
                peers.discard(previous)
            peer = RTCPeerConnection()
            peers.add(peer)
            self.bridge.phone_connected.emit(False)

            @peer.on("connectionstatechange")
            async def connection_state_change():
                connected = peer.connectionState == "connected"
                if peer.connectionState in ("failed", "closed"):
                    peers.discard(peer)
                    await peer.close()
                self.bridge.phone_connected.emit(connected)

            @peer.on("track")
            def track_received(track):
                LOG.info("Piste WebRTC reçue : %s", track.kind)
                if track.kind == "video":
                    asyncio.create_task(self._consume_video(track))
                elif track.kind == "audio":
                    asyncio.create_task(self._consume_audio(track))

            try:
                await peer.setRemoteDescription(RTCSessionDescription(sdp=body["sdp"], type="offer"))
                answer = await peer.createAnswer()
                await peer.setLocalDescription(answer)
                return JSONResponse({"sdp": peer.localDescription.sdp, "type": peer.localDescription.type})
            except Exception as exc:
                await peer.close()
                peers.discard(peer)
                LOG.exception("Négociation WebRTC échouée")
                raise HTTPException(status_code=400, detail="Négociation WebRTC impossible.") from exc

        @api.on_event("shutdown")
        async def shutdown_peers():
            await asyncio.gather(*(peer.close() for peer in list(peers)), return_exceptions=True)
            peers.clear()

        return api

    async def _consume_video(self, track) -> None:
        count = 0
        try:
            while True:
                frame = await track.recv()
                count += 1
                if count % 3:
                    continue
                array = frame.to_ndarray(format="rgb24")
                height, width, _ = array.shape
                image = QImage(array.data, width, height, int(array.strides[0]), QImage.Format.Format_RGB888).copy()
                self.bridge.frame_received.emit(image)
        except Exception:
            LOG.info("Piste vidéo mobile terminée", exc_info=True)

    async def _consume_audio(self, track) -> None:
        from av.audio.resampler import AudioResampler
        resampler = AudioResampler(format="s16", layout="stereo", rate=48_000)
        try:
            while True:
                frame = await track.recv()
                LOG.debug("Trame audio WebRTC reçue")
                for converted in resampler.resample(frame):
                    self.bridge.audio_received.emit(bytes(converted.planes[0]))
        except Exception:
            LOG.info("Piste audio mobile terminée", exc_info=True)

    def stop(self) -> None:
        server, thread = self.server, self.thread
        self.server = None
        self.thread = None
        self.token = ""
        self.url = ""
        if server:
            server.should_exit = True
        if thread and thread.is_alive():
            thread.join(timeout=5)
        self.status_changed.emit("Serveur de connexion arrêté")


class PairingDialog(QDialog):
    """Guide l'utilisateur selon le téléphone, puis affiche le QR de connexion."""

    def __init__(self, server: MobileServer, parent=None) -> None:
        super().__init__(parent)
        self.server = server
        self.setWindowTitle("Connecter un téléphone")
        self.resize(820, 610)
        self.setMinimumSize(720, 560)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(12)
        heading = QLabel("Connexion Wi-Fi")
        heading.setObjectName("Title")
        layout.addWidget(heading)
        description = QLabel("Votre téléphone et votre PC doivent utiliser le même réseau Wi-Fi.")
        description.setWordWrap(True)
        description.setObjectName("Muted")
        layout.addWidget(description)

        columns = QHBoxLayout()
        columns.setSpacing(14)
        instructions_card = QFrame()
        instructions_card.setObjectName("Card")
        instructions_layout = QVBoxLayout(instructions_card)
        instructions_layout.setContentsMargins(18, 16, 18, 16)
        instructions_layout.addWidget(QLabel("1. Choisissez votre téléphone"))
        tabs = QTabWidget()
        android = QWidget()
        android_layout = QVBoxLayout(android)
        android_layout.setContentsMargins(10, 14, 10, 10)
        android_steps = QLabel(
            "2. Ouvrez le dossier du certificat sur le PC et copiez le fichier sur le téléphone.\n\n"
            "3. Dans Paramètres Android, recherchez « Installer un certificat ». Choisissez le certificat Wi-Fi et sélectionnez le fichier reçu.\n\n"
            "4. Scannez le QR à droite, ouvrez-le dans Chrome, puis autorisez la caméra."
        )
        android_steps.setWordWrap(True)
        android_steps.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        android_layout.addWidget(android_steps)
        android_layout.addStretch(1)
        iphone = QWidget()
        iphone_layout = QVBoxLayout(iphone)
        iphone_layout.setContentsMargins(10, 14, 10, 10)
        iphone_steps = QLabel(
            "2. Ouvrez le dossier et transférez le fichier screen-studio-root-ca.mobileconfig sur l’iPhone (par exemple avec iCloud Drive).\n\n"
            "3. Ouvrez le profil téléchargé dans Réglages et touchez Installer. Activez sa confiance complète dans Réglages > Général > Informations > Réglages de confiance des certificats.\n\n"
            "4. Scannez le QR avec Appareil photo, ouvrez-le dans Safari et autorisez la caméra."
        )
        iphone_steps.setWordWrap(True)
        iphone_steps.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        iphone_layout.addWidget(iphone_steps)
        iphone_layout.addStretch(1)
        tabs.addTab(android, "Android")
        tabs.addTab(iphone, "iPhone")
        instructions_layout.addWidget(tabs, 1)
        columns.addWidget(instructions_card, 3)

        qr_card = QFrame()
        qr_card.setObjectName("Card")
        qr_layout = QVBoxLayout(qr_card)
        qr_layout.setContentsMargins(16, 14, 16, 14)
        qr_layout.addWidget(QLabel("2. Scannez ce code"))
        qr = QLabel()
        qr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        qr.setMinimumHeight(228)
        try:
            import qrcode
            image = qrcode.make(server.url)
            stream = io.BytesIO()
            image.save(stream, format="PNG")
            pixmap = QPixmap()
            pixmap.loadFromData(stream.getvalue(), "PNG")
            qr.setPixmap(pixmap.scaled(220, 220, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        except Exception as exc:
            qr.setText(f"QR indisponible : {exc}\n\n{server.url}")
            qr.setWordWrap(True)
        qr_layout.addWidget(qr, 1)
        qr_layout.addWidget(QLabel("Le code expire dans 30 minutes."), 0, Qt.AlignmentFlag.AlignHCenter)
        url = QLabel(server.url)
        url.setWordWrap(True)
        url.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        url.setObjectName("Muted")
        qr_layout.addWidget(url)
        copy_url = QPushButton("Copier le lien")
        copy_url.clicked.connect(lambda: QApplication.clipboard().setText(server.url))
        qr_layout.addWidget(copy_url)
        columns.addWidget(qr_card, 2)
        layout.addLayout(columns, 1)

        self.connection_status = QLabel("En attente du téléphone. La caméra ne démarre qu’après votre autorisation sur celui-ci.")
        self.connection_status.setObjectName("Muted")
        self.connection_status.setWordWrap(True)
        layout.addWidget(self.connection_status)
        server.bridge.phone_connected.connect(self._phone_connected)

        buttons = QHBoxLayout()
        open_folder = QPushButton("Ouvrir le dossier du certificat")
        open_folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(server.ca_path).parent))))
        guide_path = Path(__file__).parent / "assets" / "Guide-connexion-Android-iPhone-Screen-Studio.pdf"
        guide_button = QPushButton("Ouvrir le guide PDF")
        guide_button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(guide_path))))
        stop_button = QPushButton("Terminer")
        stop_button.setObjectName("Primary")
        stop_button.clicked.connect(self._stop)
        buttons.addWidget(guide_button)
        buttons.addWidget(open_folder)
        buttons.addWidget(stop_button)
        layout.addLayout(buttons)

    def _phone_connected(self, connected: bool) -> None:
        self.connection_status.setText(
            "Téléphone connecté. Vous pouvez maintenant choisir la caméra dans sa page."
            if connected else
            "En attente du téléphone. Scannez le QR et autorisez la caméra sur celui-ci."
        )

    def _stop(self) -> None:
        self.server.stop()
        self.accept()
