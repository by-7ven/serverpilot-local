# Guide d'utilisation

## La fenêtre

À gauche, la barre latérale contient :

- **Projets** : tous vos projets.
- **Espaces** : vos groupes de projets. Cliquez sur l'un d'eux pour filtrer la
  galerie.
- **Réglages** : le navigateur, le comportement à la fermeture, les sauvegardes
  et le suivi détaillé (sites en ligne, centre de santé, journal d'activité).

En bas, un badge résume la situation, par exemple « 2 sites en ligne » ou
« 1 projet à vérifier ». Cliquez dessus pour voir les projets concernés.

![Vue en liste](captures/liste.png)

## Ajouter un projet

Glissez un ou plusieurs dossiers sur la fenêtre, ou cliquez sur **Ajouter un
projet**. Choisissez le dossier du site, pas le dossier qui contient tous vos
projets. L'analyse lit les fichiers sans rien exécuter.

## Lancer, ouvrir, arrêter

Le bouton principal de chaque carte propose l'action utile :

| Bouton | Ce qu'il fait |
| --- | --- |
| **Lancer** | Démarre le site sur un port libre. |
| **Ouvrir** | Ouvre le site déjà en ligne dans le navigateur. |
| **Préparer** | Installe les dépendances, après votre accord. |
| **Construire** | Construit le site (`npm run build`), après votre accord. |
| **Diagnostic** | Explique pourquoi le projet ne peut pas encore être lancé. |

Le menu **…** de chaque carte regroupe les actions secondaires :

- partager ;
- reconstruire puis relancer ;
- configurer le lancement ;
- afficher dans le Finder ;
- relancer sur un autre port ;
- retirer de la bibliothèque. Seule la référence est retirée : le dossier reste
  sur votre Mac.

## Les modes de lancement

| Mode | Quand |
| --- | --- |
| **Site statique** | Un `index.html` à la racine ou dans `public/`. |
| **Version construite** | Un dossier `dist/`, `build/` ou `out/` déjà construit. |
| **Serveur de développement** | Un script `dev` ou `start` dans `package.json`, par exemple Vite, Next.js ou `node server.mjs`. ServerPilot transmet le port au serveur avec `--port` et la variable `PORT`. |

## La fiche d'un projet

Cliquez sur une carte pour ouvrir sa fiche. Elle contient :

- l'aperçu ;
- l'adresse, le port, la durée et la technologie ;
- les **logs en direct** quand le site tourne ;
- le diagnostic ;
- l'historique des lancements ;
- le nom affiché et les étiquettes.

## Partager un site

- **Même Wi-Fi** : un QR code ouvre le site sur votre téléphone, tant que le
  partage est actif.
- **Internet** : un lien temporaire, protégé par un code, avec une durée de
  votre choix. Il faut `cloudflared` (`brew install cloudflared`). Arrêtez le
  partage dès que vous n'en avez plus besoin.

## Aperçus

Un aperçu est pris automatiquement quand un site passe en ligne, si Chrome,
Chromium, Edge ou Brave est installé. **Créer les aperçus manquants** lance un
par un les projets prêts qui n'ont pas encore d'aperçu, les photographie, puis
les arrête. Rien n'est installé ni modifié dans les projets.

## Projets masqués

Les dossiers introuvables, les copies dans `/tmp` et les copies dans des
dossiers cachés (`.cache`…) sont masqués. Un bandeau les compte et permet de
les **afficher** ou de les **retirer de la liste**. Les fichiers ne sont
jamais supprimés.

## Raccourcis

| Raccourci | Action |
| --- | --- |
| ⌘K | Rechercher un projet |
| ⌘N | Ajouter un projet |
| ⌘, | Réglages |
