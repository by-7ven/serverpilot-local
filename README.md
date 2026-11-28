<p align="center">
  <img src="assets/serverpilot-icon.png" width="128" alt="Icône de ServerPilot">
</p>

<h1 align="center">ServerPilot Local</h1>

<p align="center">
  Lancez, surveillez et partagez vos sites en développement sur macOS, sans Terminal.
</p>

![La galerie des projets, avec le site en ligne mis en avant](docs/captures/galerie.png)

ServerPilot range vos projets web dans une galerie, avec un aperçu de chacun.
Un clic lance un site, un autre l'ouvre dans le navigateur. Les sites HTML, Vite,
Astro, Next.js et les petits serveurs Node sont reconnus sans configuration.

## Fonctionnalités

- **Galerie de projets.** Chaque projet a son aperçu, pris automatiquement au
  lancement. Une vue en liste compacte est aussi disponible.
- **Lancement en un clic.** ServerPilot trouve le bon mode (site statique,
  version construite, `npm run dev`…), choisit un port libre et l'attribue au
  serveur.
- **Le site en ligne en vedette.** Il apparaît en haut, avec sa durée, son
  adresse, et des boutons pour l'ouvrir, le partager ou l'arrêter.
- **Logs en direct** dans la fiche du projet.
- **Espaces.** Regroupez vos projets (clients, perso…) et filtrez la galerie
  depuis la barre latérale.
- **Partage.**
  - Sur le même Wi-Fi : un QR code pour ouvrir le site sur un téléphone.
  - Sur Internet : un lien temporaire, protégé par un code (nécessite
    [`cloudflared`](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/)).
- **Bibliothèque propre.** Les dossiers introuvables et les copies temporaires
  sont masqués. Vous pouvez les afficher ou les retirer en un clic.
- **Icône dans la barre des menus** pour lancer et arrêter un site sans ouvrir
  la fenêtre.

| Fiche d'un projet en ligne | Un espace |
| --- | --- |
| ![Fiche avec aperçu et logs en direct](docs/captures/fiche.png) | ![Galerie filtrée sur un espace](docs/captures/espace.png) |

## Installation

Il faut macOS 13 ou plus récent, et Python 3.12 ou plus récent.

```bash
git clone https://github.com/by-7ven/serverpilot-local.git
cd serverpilot-local
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python run_serverpilot.py
```

Pour construire l'application `ServerPilot Local.app` :

```bash
.venv/bin/pyinstaller --clean --noconfirm "ServerPilot Local.spec"
```

L'application se trouve ensuite dans `dist/`. Glissez-la dans Applications.
Comme elle n'est pas notarisée, ouvrez-la la première fois avec un clic droit,
puis **Ouvrir**.

Outils facultatifs :

- **Node.js et npm**, pour les projets qui ont un `package.json`.
- **`cloudflared`** (`brew install cloudflared`), pour le partage sur Internet.
- **Google Chrome, Chromium, Edge ou Brave**, pour les aperçus des sites. Sans
  l'un d'eux, les cartes affichent l'initiale du projet.

## Utilisation

Le [guide d'utilisation](docs/GUIDE.md) détaille chaque écran. En bref :

1. **Ajouter un projet** : glissez son dossier n'importe où sur la fenêtre.
2. Cliquez sur **Lancer**. Le site s'ouvre dans votre navigateur.
3. **Créer les aperçus manquants** lance brièvement chaque site pour le
   photographier, puis l'arrête.

## Confidentialité

ServerPilot fonctionne en local. Il n'envoie aucune donnée et ne contient
aucune télémétrie. Les sites sont servis sur `127.0.0.1`. Ils ne sont visibles
ailleurs que si vous activez le partage Wi-Fi ou Internet. Les aperçus sont
pris par un navigateur sans fenêtre, avec un profil temporaire supprimé après
usage.

Les réglages et la bibliothèque sont dans
`~/Library/Application Support/ServerPilot Local/`.

## Développement

```bash
.venv/bin/python -m pytest -q
```

L'application est écrite en Python avec PySide6 (Qt). Le cœur, dans
`serverpilot_local/core`, ne dépend pas de l'interface, qui est dans
`serverpilot_local/ui`.

## Licence

[MIT](LICENSE).
