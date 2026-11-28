# ServerPilot Local

Quand Codex doit prévisualiser un projet web sur ce Mac, utiliser la commande
ServerPilot Local par défaut :

```bash
"$HOME/Desktop/ServerPilot Local.app/Contents/MacOS/ServerPilot Local" \
  --codex start --project "$PWD"
```

Lire l'URL et le port dans la réponse JSON. Utiliser ensuite `status`, `logs`,
`restart` ou `stop` avec le même chemin de projet. La commande ouvre
automatiquement l'application en arrière-plan si elle est fermée.

Ne lancer directement un autre serveur que si ServerPilot Local est indisponible
ou si le test exige volontairement un serveur brut.

Pour chaque mise à jour, remplacer l'application installée à
`$HOME/Desktop/ServerPilot Local.app`. Ne pas ajouter de numéro de version au nom
de l'application sur le Bureau ni créer de copie versionnée. La version reste
indiquée dans les métadonnées du bundle et dans l'interface.
