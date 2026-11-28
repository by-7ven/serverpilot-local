# ServerPilot Local : notice simple

Pour la version 1.7.1. L'application à ouvrir est **ServerPilot Local.app**, sur
le Bureau. Il n'est pas nécessaire d'utiliser le Terminal pour les tâches courantes.

## Pour commencer en deux minutes

1. Ouvrez ServerPilot Local sur le Bureau.
2. Dans **Projets**, cliquez sur **Ajouter un projet** ou déposez son dossier.
3. Choisissez le dossier du site, pas seulement un fichier ni le dossier qui
   contient tous vos projets. L'analyse n'exécute aucune commande.
4. Vérifiez ce qui est proposé puis ajoutez le projet.
5. Cliquez sur **Lancer**. Si une préparation est nécessaire, lisez la commande
   proposée avant de la confirmer.
6. Quand le site est actif, cliquez sur **Ouvrir**.

Si un port est occupé, ServerPilot cherche un port libre. Utilisez toujours
l'adresse réellement affichée dans l'application.

## Les pages de l'application

| Page | À quoi elle sert |
| --- | --- |
| **Projets** | Retrouver, chercher, analyser et lancer vos sites. |
| **Espaces** | Regrouper plusieurs projets pour les lancer ou les arrêter ensemble. |
| **Sites actifs** | Voir les serveurs en marche, leurs adresses et leur durée. |
| **Santé** | Vérifier les sites et comprendre ceux qui ne répondent pas. |
| **Activité** | Relire les opérations récentes de ServerPilot sur ce Mac. |
| **Réglages** | Choisir le navigateur, le comportement à la fermeture, les sauvegardes et GitHub. |

## Retrouver et organiser un projet

- La recherche accepte un nom, un dossier ou une technologie. **Commande + K**
  place le curseur dans la recherche.
- L'étoile jaune désigne un favori. Cliquez dessus pour l'ajouter ou l'enlever.
- Les filtres **Tous**, **Favoris**, **Actifs** et **Action requise** réduisent la liste.
- Cliquez sur le projet pour ouvrir sa fiche : adresse, port, durée, technologie,
  dossier servi, diagnostic et historique des constructions.
- La fiche permet aussi de changer son nom et ses étiquettes.
- Le menu **…** rassemble les actions secondaires : Finder, diagnostic,
  configuration du lancement, nouvelle analyse, reconstruction et GitHub.
- **Retirer de la bibliothèque** enlève la référence dans ServerPilot, pas le
  dossier de votre site.

## Lancer, modifier et arrêter un site

Deux modes peuvent être proposés selon le projet :

| Mode | Quand l'utiliser |
| --- | --- |
| **Aperçu construit / statique** | Pour regarder une version préparée du site. Après des changements, une reconstruction peut être nécessaire. |
| **Serveur de développement** | Pour travailler sur le site avec son outil habituel, par exemple Vite ou un script npm. Le rafraîchissement dépend de cet outil. |

ServerPilot ne transforme pas automatiquement n'importe quel projet en site
compatible. Il explique les dépendances ou commandes manquantes. Confirmez les
installations et constructions seulement si vous faites confiance au projet.

**Ouvrir** affiche un site déjà lancé. **Arrêter** ferme son serveur. Si le site
ne répond plus, consultez **Santé** ou **Voir le diagnostic**. Le menu propose
aussi **Relancer sur un autre port**.

**Vérifier les changements** signale les fichiers modifiés ; cela ne reconstruit
pas tout seul. **Reconstruire puis relancer** prépare la nouvelle version. La
version active est conservée si la préparation échoue.

## Montrer un site à quelqu'un

### Sur le même Wi-Fi

Depuis le site actif, choisissez l'action de partage sur le réseau local.
Confirmez puis transmettez l'adresse ou faites scanner le QR code. Le téléphone
et le Mac doivent être sur le même réseau ; un pare-feu ou un Wi-Fi isolé peut
empêcher l'accès. Arrêtez le partage lorsque vous avez terminé.

### Sur Internet

1. Dans le menu **…** du projet, choisissez **Partager sur Internet**. Un projet
   arrêté peut d'abord être lancé ; cela ne crée pas encore le lien public.
2. Choisissez une durée, ou **Durée personnalisée…** pour saisir des minutes,
   heures ou jours. Un partage daté est limité à sept jours.
3. Gardez **Protéger avec un code d'accès** pour demander un code. Décochez cette
   case uniquement si toute personne ayant le lien peut voir le site.
4. Créez le lien et envoyez-le à votre destinataire, avec le code si nécessaire.

Le tableau du partage affiche le temps restant et son heure de fin. Pour changer
l'échéance, choisissez une nouvelle durée puis **Mettre à jour la durée**, ou
utilisez **+30 min**, **+1 h** ou **+2 h**. Le lien reste le même.

**Nouveau code** remplace le code. **Fermer l'accès** coupe le partage tout de
suite. Le bouton **Fermer** ferme seulement la fenêtre de gestion.

Les visiteurs et sessions sont des **estimations temporaires**, pas un comptage
fiable de personnes uniques. Les requêtes comprennent aussi des ressources du
site. Ces statistiques ne constituent pas un service d'analyse complet.

Le partage utilise Cloudflare Quick Tunnel et nécessite l'outil `cloudflared`.
Le Mac, sa connexion et le site doivent rester actifs. Une mise en veille peut
interrompre l'accès. Ce n'est pas un hébergement permanent ; ne l'utilisez pas
pour exposer des secrets ou une base de données sensible.

## Envoyer le code sur GitHub : nouveauté 1.6

**GitHub enregistre les fichiers et leurs versions. Cela ne met pas, à lui seul,
le site en ligne pour ses visiteurs.**

1. Ouvrez **Réglages > GitHub > Gérer la connexion GitHub**.
2. Cliquez sur **Connecter GitHub**, puis terminez la connexion officielle dans
   le navigateur avec le code affiché. Git et l'outil GitHub CLI (`gh`) doivent
   être installés. Le bouton d'installation ouvre le site officiel de cet outil.
3. Dans **Projets > …**, choisissez **Publier / mettre à jour sur GitHub**.
4. Choisissez **Créer un dépôt**, donnez un nom, puis choisissez **Privé** ou
   **Public**. Un nouveau dépôt est privé par défaut.
5. Relisez les fichiers à envoyer et **Voir les exclusions**. Un fichier ignoré
   par votre `.gitignore` ne sera pas envoyé.
6. Cliquez sur **Publier sur GitHub**, puis confirmez la destination affichée.
7. Utilisez **Ouvrir le dépôt GitHub** pour contrôler le résultat.

Pour vos prochains envois, rouvrez ce même dialogue et cliquez sur **Actualiser**,
puis **Envoyer les modifications**. Si les fichiers n'ont pas changé, le dialogue
affiche **À jour sur GitHub**.

Pour un dépôt existant, saisissez `compte/nom-du-depot`, puis cliquez sur
**Vérifier le dépôt existant**. ServerPilot utilise une branche dédiée plutôt
que de remplacer sa branche principale. Le dépôt doit vous autoriser à écrire.

Les `.env`, clés privées et bases locales reconnues, liens symboliques,
dépendances et workflows GitHub sont exclus. **Ce filtrage ne garantit pas
l'absence de tous les secrets : relisez votre code avant de publier**, surtout
en public. L'historique Git original n'est pas importé et le Git du dossier de
travail n'est pas modifié. Les futurs envois peuvent retirer de la branche gérée
les fichiers que vous avez supprimés du projet.

Si quelqu'un a modifié la branche à distance, ServerPilot refuse de l'écraser.
Ne forcez pas l'envoi : vérifiez d'abord les modifications sur GitHub.

## Retrouver ses projets GitHub : nouveauté 1.7

Dans **Projets**, cliquez sur **Mes projets GitHub**. Ce bouton est également
disponible dans **Réglages > GitHub**. Connectez votre compte avec le bouton
habituel si nécessaire, puis revenez dans cette fenêtre et faites **Actualiser**.
**Charger la suite** affiche les dépôts suivants quand la liste est longue.

Choisissez le dépôt puis l'action souhaitée :

| Bouton | Ce qui se passe |
| --- | --- |
| **Ouvrir ma version locale** | Lance le dossier de travail que vous avez associé, sans téléchargement ni synchronisation. |
| **Prévisualiser la version GitHub** | Télécharge une copie séparée de la branche par défaut et du commit affiché, puis propose son lancement normal. |
| **Visiter le site en ligne** | Ouvre le lien enregistré dans ServerPilot, ou cherche une adresse GitHub Pages ou déclarée dans le dépôt. Ne télécharge pas le projet. |

Pour le premier bouton, utilisez d'abord **Associer mon dossier local…** et
choisissez votre véritable dossier de travail. ServerPilot ne devine pas cette
association à partir du nom et ne remplace pas son contenu.

Un aperçu porte le nom **aperçu GitHub**, sa branche et son commit. Il n'est pas
le dossier où vous devez continuer votre travail. Une copie identique et intacte
peut être réutilisée ; un nouveau commit utilise un autre dossier. Un aperçu
modifié n'est jamais remplacé silencieusement. Les installations et constructions
restent soumises à confirmation : un dossier séparé n'est pas un bac à sable
permettant d'exécuter du code non fiable sans risque.

Le téléchargement n'importe pas les `.env` de votre dossier local. Certains
projets auront donc besoin d'une configuration propre avant de fonctionner.
Les aperçus sont stockés dans les données de ServerPilot, pas dans votre projet.
Ce premier lot impose un plafond de cache et ne supprime pas automatiquement
d'anciens aperçus : un cache plein produit un message plutôt qu'un effacement.

Sans hébergement connu, **Visiter le site en ligne** explique qu'il n'y a pas
d'adresse disponible. Cela n'active pas GitHub Pages et ne rend jamais un dépôt
public. Une adresse déclarée dans GitHub peut être indisponible ou ancienne.
Si le site est déjà hébergé, saisissez son adresse HTTPS dans le champ facultatif
puis cliquez sur **Enregistrer l'adresse**. Ce lien est conservé seulement dans
ServerPilot, séparément de vos associations locales. Videz le champ et enregistrez
pour retirer ce raccourci, sans supprimer le site ni le dépôt.

**Netlify n'est pas obligatoire.** GitHub Pages peut héberger directement un
site statique. Avec GitHub Free, le dépôt doit être public ; les offres compatibles
comme GitHub Pro permettent un dépôt privé. Le site Pages reste généralement
public même si le dépôt est privé. Pages ne fait pas fonctionner un serveur ni
une base de données. Voir les [conditions GitHub Pages](https://docs.github.com/en/pages/getting-started-with-github-pages/what-is-github-pages)
et la [documentation de publication](https://docs.github.com/en/pages/getting-started-with-github-pages/creating-a-github-pages-site).

Le choix d'autres branches et la synchronisation du véritable dossier local
ne sont pas ajoutés dans ce premier lot.

## Quitter sans laisser tourner les sites

L'icône mini-serveur de la barre des menus donne accès aux sites, à **Tout arrêter**
et à **Quitter**. Quand cette icône est disponible, le bouton rouge de la fenêtre
masque l'application : ce n'est pas une fermeture complète.

Dans **Réglages > Fermeture**, laissez **Arrêter tous les sites en quittant**
activé pour fermer les serveurs en quittant réellement l'application. Les
partages temporaires se ferment quand ServerPilot quitte. Les changements de
réglages se valident avec **Enregistrer**.

## Sauvegarder et entretenir

- **Réglages > Données et sauvegardes > Exporter une sauvegarde** conserve la
  bibliothèque, les espaces et les réglages. **Cela ne sauvegarde pas le code de
  vos sites**, les serveurs actifs, les journaux ni les accès de partage.
- **Restaurer une sauvegarde** permet de récupérer ces références et réglages.
  Relisez la confirmation avant de remplacer votre configuration.
- Dans **Entretien**, choisissez la durée de conservation des journaux. Le
  nettoyage ne supprime pas les journaux utilisés par un serveur actif.
- Dans **À propos**, consultez la version, recherchez une mise à jour ou revoyez
  le guide. La recherche ne constitue pas une installation automatique.

## Si quelque chose ne fonctionne pas

| Message ou problème | Que faire |
| --- | --- |
| **Disque débranché** | Rebranchez le disque contenant le projet, puis réessayez l'analyse. |
| **Dossier introuvable** | Utilisez **Retrouver le dossier** si vous l'avez déplacé. |
| **Accès refusé au dossier** | Sélectionnez de nouveau le dossier dans ServerPilot et vérifiez les autorisations macOS utiles. |
| **Action requise** | Ouvrez le diagnostic et suivez l'action indiquée. Ne lancez pas des installations au hasard. |
| **Le site ne répond plus** | Dans **Santé**, analysez puis relancez le site concerné. Consultez son journal si cela persiste. |
| **Le pont Codex refuse l'accès** | Demandez à Codex de réessayer avec l'autorisation nécessaire. Ce refus peut venir de son environnement restreint, pas du site. |
| **Le pont Codex met trop longtemps** | Attendez puis réessayez. Ne lancez pas plusieurs copies de ServerPilot. |
| **GitHub refuse l'envoi** | Vérifiez le compte connecté, les droits du dépôt, sa visibilité et les changements distants, puis actualisez l'aperçu. |

## Utiliser ServerPilot avec Codex

Demandez simplement : « Lance l'aperçu de ce projet avec ServerPilot Local ».
Codex doit utiliser l'application du Bureau, lire son adresse réelle et demander
une autorisation lorsque son environnement bloque le pont local. Les commandes
techniques sont détaillées dans le README du projet.

## Les trois usages à ne pas confondre

| Ce que vous voulez faire | Fonction à utiliser |
| --- | --- |
| Travailler ou consulter le site sur ce Mac | **Lancer / Ouvrir** |
| Montrer temporairement le résultat à quelqu'un | **Partager sur Internet** ou partage Wi-Fi |
| Conserver ou transmettre le code et ses versions | **GitHub** |

Un hébergement permanent qui reste accessible Mac éteint n'est pas ajouté par la
version 1.6.
