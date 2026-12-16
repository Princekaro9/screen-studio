# SCREEN STUDIO

Application Windows de capture locale construite avec Python 3.11, PySide6, FastAPI, aiortc et FFmpeg. Interface et documentation en français avec architecture prête pour l'anglais. L'identité visuelle associe une navigation violette, des surfaces blanches et un logo vectoriel dédié.

## Fonctions disponibles

- Capture de l'écran ou de tous les écrans, d'une fenêtre visible ou d'une zone sélectionnée à la souris.
- Enregistrement MP4 H.264 en 720p, 1080p, 1440p ou 4K et 24, 30 ou 60 FPS; curseur, pause, reprise et arrêt.
- Caméra mobile Wi-Fi via QR temporaire, HTTPS local et WebRTC. Aperçu de la caméra dans le Studio, réglages de l'incrustation PIP (forme, position, opacité, bordure, miroir et ombre) et composition dans le MP4.
- Micro PC, son système Windows WASAPI et micro du téléphone en AAC, avec réglage de niveau et pause synchronisée.
- Caméra USB via une caméra réellement exposée à Windows/DirectShow; choix du périphérique, détection séparée et avertissement si elle se déconnecte pendant une capture.
- Bibliothèque SQLite, recherche, lecture, renommage, suppression confirmée, ouverture du dossier et édition simple (coupe début/fin, retrait d'une portion, export MP4).
- Préférences locales, journalisation et interface sombre FR/EN.

## Compatibilité et limites vérifiées

Le transport mobile a été validé avec un pair WebRTC local synthétique, pas avec un téléphone physique. Le navigateur du téléphone demande toujours l'autorisation caméra/micro; l'accès exige HTTPS et confiance accordée au certificat local. Aucun flux n'est envoyé vers un serveur externe.

Le mode USB lit les périphériques vidéo DirectShow de Windows. Un Android ne sera disponible que si sa configuration ou un accessoire expose réellement une caméra UVC à Windows; ADB seul ne donne pas accès à la caméra Android. Cet ordinateur de développement n'a retourné aucun périphérique DirectShow pendant la vérification. L'accès à la caméra d'un iPhone par USB n'est pas fourni par cette application : utiliser le mode Wi-Fi ou une caméra compatible avec le mode Continuity d'Apple séparément, si l'environnement le permet.

L'aperçu en direct de l'écran et la détection des clics ne sont pas encore implémentés. L'interface affiche explicitement que FFmpeg enregistre indépendamment de l'aperçu. Un installateur Windows natif n'est pas encore fourni. Les fonctions caméra réelle et USB doivent être validées sur le téléphone et le matériel de destination avant distribution.

## Installation en développement (PowerShell)

Installez Python 3.11 64 bits et FFmpeg (avec `gdigrab`, `libx264` et `ffprobe`), puis ouvrez PowerShell dans le dossier du projet :

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
python -m screen_studio
```

FFmpeg et ffprobe doivent être accessibles depuis le `PATH`. Les préférences, certificats et journaux sont stockés localement dans le profil Windows. Les vidéos sont enregistrées dans `Videos\Screen Studio` par défaut; le dossier est modifiable dans Paramètres.

## Appairer un téléphone par Wi-Fi

1. Reliez le téléphone et le PC au même réseau local.
2. Dans le Studio, choisissez **Connecter un téléphone en Wi-Fi**, puis sélectionnez l'onglet Android ou iPhone.
3. Au premier appairage, ouvrez le dossier du certificat et transférez `screen-studio-root-ca.crt` sur le téléphone. Suivez les instructions de la fenêtre ou du [guide illustré](output/pdf/Guide-connexion-Android-iPhone-Screen-Studio.pdf).
4. Scannez le QR affiché, ouvrez le lien dans Chrome ou Safari, puis autorisez la caméra. Le micro mobile reste facultatif.

Le QR est temporaire (30 minutes). **Arrêter la connexion** ou quitter l'application arrête le serveur local. Le serveur est lié à l'interface réseau privée sélectionnée, sans redirection de port vers Internet.

## Vérifications effectuées dans cet environnement

- Compilation des modules Python et démarrage de l'interface avec ses quatre sections.
- Enregistrement FFmpeg réel, pause/reprise, audio et composition PIP; résultat contrôlé avec ffprobe.
- Serveur HTTPS local, autorisation de jeton invalide refusée, négociation WebRTC de contrôle et réception de vidéo/audio synthétiques.
- Enregistrement réel de zone personnalisée et de fenêtre Windows : fichiers H.264 1280×720 vérifiés avec ffprobe.
- Bibliothèque SQLite et export de montage simple vérifiés avec médias de test.

Ce sont des vérifications de développement, pas une certification de compatibilité sur toutes les cartes graphiques, caméras, navigateurs ou versions de Windows. Pour vérifier la capture sur votre PC, démarrez l'application, sélectionnez une fenêtre ou **Zone personnalisée…**, enregistrez quelques secondes, puis lisez le MP4 dans la Bibliothèque.
