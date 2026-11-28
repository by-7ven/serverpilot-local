# ServerPilot Local

ServerPilot Local analyse, prépare et lance des projets web sur macOS sans passer par le Terminal.

Prise en main : [notice simple de l'application](docs/NOTICE-SIMPLE.md).

La v1.7.0 ajoute « Mes projets GitHub » : liste paginée des dépôts du compte,
association explicite au dossier de travail local, aperçu séparé d'un commit
GitHub et ouverture d'une adresse de site déjà configurée. Prévisualiser GitHub
ne synchronise jamais le dossier de travail. Les copies sont conservées dans
un cache borné ; aucune purge automatique ni publication publique n'est ajoutée.

La v1.6.0 ajoute la connexion GitHub, l'aperçu des fichiers à envoyer, la création
d'un dépôt privé ou public et les mises à jour suivantes. Les diagnostics
distinguent désormais un disque débranché, un dossier déplacé et un refus d'accès
au pont Codex, avec une action à suivre pour chaque cas.

La v1.5.0 transforme un partage Internet actif en tableau de bord temporaire.
Elle affiche les sessions estimées, leur activité récente, les requêtes et le
temps restant, sans enregistrer d'adresse IP, d'User-Agent brut ni de donnée
persistante. Les raccourcis `+30 min`, `+1 h` et `+2 h` prolongent l'échéance
existante sans changer le lien, le code ou le tunnel.

La v1.4.1 conserve correctement les partages de deux heures ou plus, permet de
choisir un accès protégé par code ou un lien sans code avec avertissement, et
modernise les Réglages dans une présentation inspirée de macOS.

La v1.4.0 rend le partage Internet protégé accessible depuis chaque projet et
depuis la barre des menus. Un projet arrêté peut être lancé puis présenté dans
le dialogue de partage, sans ouvrir automatiquement son adresse locale et sans
créer de lien public avant confirmation. Les projets déjà partagés permettent
aussi de gérer l'accès, copier le lien ou le fermer depuis le menu macOS.

La v1.3.0 transforme la bibliothèque en centre de projet compact. Les favoris et
les projets récents sont identifiables dès l'ouverture, les filtres affichent
leurs volumes et `⌘K` place directement le curseur dans la recherche. La barre
des menus distingue les sites actifs de cinq lancements rapides au maximum et
propose des actions contextuelles sans contourner les contrôles de ServerPilot.
Les lancements et arrêts produisent une notification uniquement après un résultat
confirmé.

La v1.2.0 renforce la fiabilité quotidienne. Chaque analyse se termine par un
état explicite et peut être relancée uniquement pour le projet concerné. Les
démarrages vérifient réellement la réponse HTTP, les collisions de ports sont
réparées automatiquement et une relance sur un autre port reste disponible.
Une page Activité résume localement les actions récentes sans conserver de
secrets. Les anciens journaux ServerPilot sont nettoyés selon une durée réglable,
sans toucher à ceux des sites actifs.

La v1.1.0 ajoute une sauvegarde portable de la bibliothèque, des espaces et des
réglages, un guide de première ouverture et une vérification sécurisée des mises
à jour. Elle conserve aussi l'analyse d'un projet lorsque son dossier est trop volumineux
pour la surveillance automatique des changements. Le projet reste donc « Prêt »
au lieu de revenir par erreur à « Analyse… ».

La v1.0.8 termine localement les rares analyses absentes après le travail
d'arrière-plan. Une actualisation déjà demandée est regroupée et le cache évite
les recalculs identiques : la liste ne peut plus rester indéfiniment sur
« Analyse… ».

La v1.0.7 accepte les résultats valides d'une analyse même lorsqu'une reprise a
créé entre-temps une nouvelle génération de travail.

La v1.0.6 conserve une copie interne de chaque résultat d'analyse afin que la
liste puisse les récupérer même si macOS ou Qt retarde un signal graphique.

La v1.0.5 reprend automatiquement les projets restés sans résultat lorsqu'une
analyse est interrompue par une fermeture ou une mise à jour. Après deux échecs,
un diagnostic explicite remplace l'état « Analyse… » permanent.

La v1.0.4 remplace les caractères typographiques de l'interface par une
bibliothèque d'icônes vectorielles cohérente. Les favoris actifs redeviennent
jaunes, les états utilisent de vraies pastilles ou icônes et le pictogramme de
l'application n'a plus de fond noir parasite.

La v1.0.3 corrige la sélection de navigation en retirant la barre verticale qui
apparaissait à gauche de la page active.

La v1.0.2 retire les codes visuels de tableau de bord : palette graphite neutre,
lignes de projets plus compactes, rayons réduits, états sans gros badges et
sélection latérale grise. Le bleu est désormais réservé aux actions principales
et au focus clavier.

La v1.0.1 renforce le contraste de la nouvelle interface sur les bureaux sombres :
barre latérale bleu-gris, cartes mieux séparées, bordures plus lisibles et textes
secondaires plus clairs. L'icône serveur reçoit également un fond bleu ardoise et
un contour lumineux discret pour rester visible dans le Finder et le Dock.

La v1.0 inaugure une interface plus sobre et plus dense, inspirée des outils de
développement macOS : palette graphite, surfaces plus plates, hiérarchie
typographique simplifiée et couleurs réservées aux actions et aux états. Une
nouvelle icône de serveur identifie l'application dans le Finder, le Dock et la
barre latérale.

La durée d'un partage Internet peut maintenant être choisie parmi huit raccourcis,
réglée précisément en minutes, heures ou jours, ou laissée active jusqu'à l'arrêt
du site. ServerPilot affiche l'heure exacte de fermeture et permet de modifier
l'expiration d'un partage actif sans changer son lien ni son code. Un partage daté
est limité à sept jours.

La v0.12 permet de montrer temporairement un site local à une personne qui n'est
pas sur le même réseau. Depuis un site actif, l'action « Partager sur Internet »
crée un lien HTTPS et un code d'accès temporaire. Le lien peut être copié ou
transmis avec un QR code, le code peut être renouvelé et l'accès peut être fermé
immédiatement. Les sessions, le portail et le tunnel sont également arrêtés avec
le site ou lorsque l'application quitte.

Le partage vise uniquement le port du site choisi et passe par un portail local
protégé. Le code est haché en mémoire, les tentatives sont limitées et les réponses
publiques ne révèlent pas le jeton interne de ServerPilot. Cette fonction utilise
un Cloudflare Quick Tunnel pour les aperçus temporaires; elle ne remplace pas un
hébergement de production.

La v0.11 accélère la bibliothèque avec un cache d'analyse persistant, une signature
légère des fichiers et jusqu'à trois analyses en parallèle. Le projet demandé est
prioritaire et le lancement attend son résultat sans figer l'interface. La fiche
indique maintenant la durée de l'analyse, l'utilisation éventuelle du cache et une
action française adaptée au premier problème détecté.

La v0.10 ajoute un centre de santé qui vérifie les serveurs sans bloquer
l'interface. Il distingue un site sain, un processus vivant mais sans réponse, un
dossier devenu inaccessible, un ancien enregistrement déjà nettoyé et un port
repris par une autre application. Les explications restent en français et chaque
incident propose une seule action sûre : relancer, arrêter, ouvrir les données ou
masquer une réparation terminée.

Le registre des serveurs actifs est maintenant validé plus strictement. Un fichier
endommagé est sauvegardé avant d'être recréé et les entrées invalides sont retirées
sans perdre les enregistrements valides. ServerPilot vérifie aussi l'identité et le
groupe du processus avant de lui envoyer un signal; il ne ferme jamais une
application inconnue uniquement parce qu'elle utilise le même port.

La v0.9 ajoute un import guidé avant l'ajout à la bibliothèque. Un ou plusieurs
dossiers peuvent être déposés dans la page Projets; ServerPilot les analyse sans
exécuter de commande, explique les marqueurs trouvés et montre le mode de
lancement proposé, la commande, le port et le dossier de travail. Les projets
incompatibles ou incomplets reçoivent une explication et une action claire.

L'import groupé est enregistré en une seule opération et ne modifie jamais les
sites déjà actifs. Lorsqu'un dossier contient directement plusieurs projets,
ServerPilot propose de les analyser séparément plutôt que d'ajouter le dossier
parent par erreur.

La v0.8.1 affine l'interface de la v0.8 : les cartes conservent deux actions
principales et regroupent le reste dans un menu, les états sont plus lisibles,
les petites fenêtres respirent mieux et les libellés français sont homogènes.
Des infobulles expliquent les commandes sans alourdir l'écran.

La v0.8 transforme l'application en poste de travail local. Chaque site statique
reçoit une adresse stable de type `nom-du-projet.localhost:port`, ce qui sépare
les origines dans le navigateur et évite qu'un ancien cache ou service worker
contrôle un autre projet. Aucun fichier DNS système n'est modifié.

La nouvelle page Espaces regroupe plusieurs projets et permet de les lancer ou de
les arrêter ensemble avec un bilan projet par projet. La fiche et la bibliothèque
peuvent vérifier les changements de fichiers à la demande; ServerPilot signale les
modifications mais ne reconstruit jamais automatiquement.

Un site actif peut aussi être partagé temporairement avec un téléphone connecté
au même Wi-Fi. ServerPilot demande une confirmation, ouvre un relais lié à
l'adresse privée du Mac, affiche l'adresse réseau et un QR code local, puis ferme
le partage à la demande ou lorsque l'application quitte.

La v0.7.2 corrige un blocage de Chrome provoqué par le nettoyage global du cache.
Les prévisualisations utilisent désormais l'origine locale propre `127.0.0.1`,
sans en-tête `Clear-Site-Data`, tout en conservant la politique sans cache et les
réponses complètes qui empêchent d'afficher les fichiers d'un ancien projet.

La v0.7.1 fiabilise les prévisualisations statiques : HTML, CSS, JavaScript et
images sont toujours renvoyés depuis le dossier actuellement servi, même lorsqu'un
port a déjà été utilisé pour un autre projet. Le serveur applique une politique
sans cache à toutes les ressources et ne répond plus `304 Not Modified` aux
anciens validateurs du navigateur.

La v0.7 permet à Codex de piloter directement l'application. Une commande locale
JSON peut inspecter, ajouter, lancer, ouvrir, vérifier, relancer ou arrêter un
projet et lire ses dernières lignes de journal. Elle rejoint un socket Unix privé
appartenant à l'application : aucun port réseau d'administration n'est ouvert et
Codex ne modifie jamais directement les fichiers internes de ServerPilot.

Si l'application est fermée, la commande la lance discrètement et attend son pont.
Les installations, constructions, commandes personnalisées et changements de mode
restent soumis à une confirmation dans l'interface.

La v0.6 ajoute les serveurs de développement permanents. ServerPilot détecte les
scripts `dev`, `start` et `preview` de npm, pnpm, yarn ou bun sans exécuter leur
contenu pendant l'analyse. Au premier lancement, une feuille permet de choisir
entre l'aperçu construit et le serveur de développement; elle montre la commande
exacte, le dossier de travail et le port avant l'exécution.

Les commandes personnalisées utilisent des arguments structurés, exigent le
marqueur `{port}` et ne passent jamais par un shell. Si le port demandé est occupé,
ServerPilot choisit un port libre et affiche l'adresse réellement utilisée. Le
superviseur garde le serveur identifiable après la fermeture ou la réouverture de
l'app, borne ses logs et arrête tout son groupe de processus.

La fiche projet regroupe l'état, l'adresse, le port, la durée,
framework, dossier servi, diagnostic français, historique des constructions, nom
personnalisé et étiquettes. Les détails techniques restent repliables et une
notification macOS annonce la fin d'une construction.

Une icône mini-serveur dans la barre des menus permet de retrouver les sites actifs,
d'ouvrir ServerPilot, de tout arrêter ou de quitter proprement. Le bouton rouge
masque maintenant la fenêtre quand cette icône est disponible; l'action Quitter
applique toujours le réglage d'arrêt des serveurs. Les anciennes constructions
temporaires appartenant à ServerPilot sont nettoyées automatiquement.

La détection statique reconnaît les sites HTML, Astro, Vite et React avec Vite, choisit le
gestionnaire depuis le lockfile et demande toujours une confirmation avant
d'installer des dépendances. La reconstruction d'un site actif reste isolée afin
que sa version actuelle demeure disponible en cas d'échec.

## Développement

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
brew install cloudflared
.venv/bin/python -m serverpilot_local.app
```

`cloudflared` est nécessaire uniquement pour « Partager sur Internet ». Les
prévisualisations locales et le partage sur le même Wi-Fi restent disponibles
sans cet outil.

## Publication GitHub

Dans les Réglages, choisissez « Gérer la connexion GitHub », ou ouvrez la fiche
d'un projet puis « GitHub · Publier le projet ». Git et l'outil officiel GitHub CLI
doivent être installés sur le Mac. La connexion s'effectue sur GitHub dans le
navigateur ; ServerPilot ne demande ni mot de passe ni token à coller.

La liste des fichiers et des exclusions est préparée avant toute publication.
Un nouveau dépôt est privé par défaut. Dans un dépôt existant, une branche
`serverpilot-…` dédiée est créée ; la branche principale est conservée. Une fois
le projet publié, le même panneau propose « Envoyer les modifications » ou
« À jour sur GitHub » et affiche le dépôt et le dernier envoi.

Chaque envoi est confirmé par l'utilisateur et produit un instantané des fichiers
actuels. Le dossier source, son dépôt Git et son historique ne sont pas modifiés.
Les règles `.gitignore` sont prises en compte. Les `.env` hors modèles, clés
privées reconnues, bases locales, dépendances, fichiers générés et automatisations
`.github/workflows` sont exclus. La détection de clés ne remplace pas la revue des
fichiers avant publication. Les répertoires de préparation sont temporaires.

La publication est refusée si les fichiers, le compte ou la visibilité ont changé
depuis l'aperçu, ou si la branche distante a été modifiée par un autre outil.
Enregistrer le code sur GitHub ne met pas le site en ligne : un hébergement
permanent fera l'objet d'une évolution distincte.

Références : [connexion GitHub CLI](https://cli.github.com/manual/gh_auth_login),
[création de dépôt](https://cli.github.com/manual/gh_repo_create).

## Tests

```bash
.venv/bin/python -m pytest -q
QT_QPA_PLATFORM=offscreen .venv/bin/python -m serverpilot_local.app --smoke-test
```

## Build macOS

```bash
.venv/bin/pyinstaller --clean --noconfirm "ServerPilot Local.spec"
```

Installer le bundle sous le nom `ServerPilot Local.app` sur le Bureau. À chaque
mise à jour, remplacer l'application à ce même emplacement, sans ajouter de
numéro de version au nom ni créer de copie supplémentaire. La version est
indiquée dans les métadonnées du bundle et dans l'application.

Pour prévisualiser le projet courant depuis Codex :

```bash
"$HOME/Desktop/ServerPilot Local.app/Contents/MacOS/ServerPilot Local" \
  --codex start --project "$PWD"
```

La sortie contient notamment `url`, `port`, `httpAvailable` et
`uptimeSeconds`. Les autres commandes utilisent le même format :

```bash
SERVERPILOT="$HOME/Desktop/ServerPilot Local.app/Contents/MacOS/ServerPilot Local"
"$SERVERPILOT" --codex inspect --project "$PWD"
"$SERVERPILOT" --codex list --limit 50
"$SERVERPILOT" --codex status --project "$PWD"
"$SERVERPILOT" --codex logs --project "$PWD" --tail 120
"$SERVERPILOT" --codex restart --project "$PWD"
"$SERVERPILOT" --codex stop --project "$PWD"
```

La commande `list` renvoie au maximum 50 projets à la fois et fournit
`nextCursor` lorsqu'une page suivante est disponible.
