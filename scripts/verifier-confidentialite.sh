#!/bin/zsh
# Vérifie qu'aucune donnée personnelle ne part sur GitHub.
#
#   scripts/verifier-confidentialite.sh            # vérifie tous les fichiers suivis
#   (hook pre-push)                                # vérifie ce qui va être envoyé
#
# Les mots sensibles sont lus dans ~/.config/publication-privee/motifs.txt
# (ou $MOTIFS_CONFIDENTIELS). Ce fichier n'est jamais dans le projet.
# Vérifications :
#   1. contenu des fichiers (à la pointe envoyée) ;
#   2. tout ce que les commits envoyés ont ajouté ou retiré, y compris
#      ce qui a été supprimé ensuite ;
#   3. messages de commit ;
#   4. auteurs : seules les adresses @users.noreply.github.com sont acceptées.
set -u
# Le hook pre-push reçoit le nom du dépôt distant en premier argument.
# « prive » est la sauvegarde privée : elle peut contenir l'historique complet.
if [[ "${1:-}" == "prive" ]]; then
  echo "Dépôt privé « prive » : pas de vérification."
  exit 0
fi
MOTIFS="${MOTIFS_CONFIDENTIELS:-$HOME/.config/publication-privee/motifs.txt}"
ROUGE=$'\e[31m'; VERT=$'\e[32m'; JAUNE=$'\e[33m'; FIN=$'\e[0m'

if [[ ! -f "$MOTIFS" ]]; then
  echo "${JAUNE}Pas de liste de mots sensibles ($MOTIFS) : vérification ignorée.${FIN}"
  exit 0
fi
LISTE="$(mktemp)"
trap 'rm -f "$LISTE"' EXIT
grep -v -E '^\s*(#|$)' "$MOTIFS" > "$LISTE"

probleme=0
signaler() { echo "${ROUGE}✗ $1${FIN}"; probleme=1; }

verifier() {
  local pointe="$1" plage="$2"
  # 1. Fichiers à la pointe envoyée.
  local trouves
  trouves="$(git grep -I -n -i -F -f "$LISTE" "$pointe" -- . ':!*.png' ':!*.jpg' ':!*.icns' 2>/dev/null | head -20)"
  [[ -n "$trouves" ]] && signaler "Mots sensibles dans les fichiers :" && echo "$trouves"
  # 2. Contenu ajouté ou retiré par les commits envoyés.
  trouves="$(git log -p --format= $plage -- . ':!*.png' ':!*.jpg' ':!*.icns' 2>/dev/null \
    | grep -E '^[+-]' | grep -v -E '^(\+\+\+|---) ' | grep -i -F -f "$LISTE" | head -10)"
  [[ -n "$trouves" ]] && signaler "Mots sensibles dans l'historique des modifications :" && echo "$trouves"
  # 3. Messages de commit.
  trouves="$(git log --format='%h %B' $plage | grep -i -F -f "$LISTE" | head -10)"
  [[ -n "$trouves" ]] && signaler "Mots sensibles dans les messages de commit :" && echo "$trouves"
  # 4. Auteurs et committers.
  trouves="$(git log --format='%h %ae %ce' $plage | grep -v -E ' [^ ]+@users\.noreply\.github\.com [^ ]+@users\.noreply\.github\.com$' | head -10)"
  [[ -n "$trouves" ]] && signaler "Adresse e-mail personnelle dans les commits (attendu : …@users.noreply.github.com) :" && echo "$trouves"
  # Images : impossible à lire automatiquement, on les liste pour un coup d'œil.
  local images
  images="$(git log --diff-filter=A --name-only --format= $plage -- '*.png' '*.jpg' '*.jpeg' | sort -u)"
  [[ -n "$images" ]] && echo "${JAUNE}Images envoyées (à vérifier à l'œil) :${FIN}" && echo "$images"
}

if [[ -t 0 ]] || [[ "${1:-}" == "--tout" ]]; then
  verifier HEAD HEAD
else
  # Appelé par le hook pre-push : « réf_locale sha_local réf_distante sha_distant » par ligne.
  zero=0000000000000000000000000000000000000000
  while read -r _ sha_local _ sha_distant; do
    [[ "$sha_local" == "$zero" ]] && continue
    if [[ "$sha_distant" == "$zero" ]]; then
      plage="$sha_local --not --remotes"
    else
      plage="$sha_distant..$sha_local"
    fi
    verifier "$sha_local" "$plage"
  done
fi

if (( probleme )); then
  echo "${ROUGE}Envoi bloqué : retire ces données avant de publier.${FIN}"
  exit 1
fi
echo "${VERT}✓ Aucune donnée personnelle détectée.${FIN}"
