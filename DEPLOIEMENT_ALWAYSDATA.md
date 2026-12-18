# Installer le calendrier B12 sur alwaysdata

Ce guide installe une **deuxième copie** du calendrier sur alwaysdata.
Le calendrier sur Render continue de fonctionner normalement pendant ce temps.
La bascule (étape 7) ne se fait que quand tout est testé.

Dans les commandes, remplace `COMPTE` par le nom de ton compte alwaysdata.

---

## 1. Créer le compte

1. Créer un compte sur alwaysdata et choisir l'offre **Public Cloud – Small** (50 Go).
2. Dans **Accès distant > SSH**, activer l'accès SSH avec mot de passe pour l'utilisateur principal.

## 2. Créer la base de données

1. **Bases de données > PostgreSQL > Ajouter une base de données**.
   Nom proposé : `COMPTE_b12`.
2. Dans **Bases de données > PostgreSQL > Utilisateurs**, noter l'utilisateur et son mot de passe.
3. L'adresse de connexion (à garder pour plus tard, **ne jamais la mettre sur GitHub**) a cette forme :

   ```
   postgresql://UTILISATEUR:MOT_DE_PASSE@postgresql-COMPTE.alwaysdata.net/COMPTE_b12
   ```

## 3. Installer le code

Se connecter en SSH (`ssh COMPTE@ssh-COMPTE.alwaysdata.net`), puis :

```bash
git clone https://github.com/audreychatillon/b12-calendar.git
cd b12-calendar
git checkout claude/project-thread-yls4re   # la branche de test

python -m venv ~/b12-env
~/b12-env/bin/pip install -r requirements.txt
```

## 4. Préparer le dossier des PDF

Les PDF (setlists et partitions) sont rangés **hors du code**, dans `~/donnees-b12`.
Ainsi une mise à jour du code ne les écrase jamais, et il y a 50 Go de place.

```bash
mkdir -p ~/donnees-b12/setlists ~/donnees-b12/partitions
cp ~/b12-calendar/static/img/setlists/*.pdf   ~/donnees-b12/setlists/
cp ~/b12-calendar/static/img/partitions/*.pdf ~/donnees-b12/partitions/
```

Pour ajouter beaucoup de partitions d'un coup, on peut aussi les déposer
dans ce dossier par SFTP (FileZilla, avec les mêmes identifiants que SSH).

## 5. Copier les données de Neon vers alwaysdata

Toujours en SSH. L'adresse Neon se trouve dans Render (variable `DATABASE_URL`)
ou dans le tableau de bord Neon.

```bash
# 1. Créer les tables
psql "ADRESSE_ALWAYSDATA" -f ~/b12-calendar/schema.sql

# 2. Copier les données (sans recréer les tables)
pg_dump --data-only --no-owner --no-privileges "ADRESSE_NEON" | psql "ADRESSE_ALWAYSDATA"
```

Pour un test, cette copie peut être refaite autant de fois que nécessaire :
il suffit de vider la base alwaysdata avant
(`psql "ADRESSE_ALWAYSDATA" -c "DROP TABLE partitions, morceaux, presences, evenements, membres"`),
puis de relancer les deux commandes. **Neon n'est jamais modifié** par ces commandes.

## 6. Créer le site

**Web > Sites > Ajouter un site** :

| Champ | Valeur |
|---|---|
| Adresses | `COMPTE.alwaysdata.net` (adresse de test fournie) |
| Type | **Python WSGI** |
| Chemin de l'application | `/home/COMPTE/b12-calendar/wsgi.py` |
| Répertoire de travail | `/home/COMPTE/b12-calendar` |
| Répertoire du virtualenv | `/home/COMPTE/b12-env` |
| Variables d'environnement | `DATABASE_URL=ADRESSE_ALWAYSDATA`<br>`DOSSIER_FICHIERS=/home/COMPTE/donnees-b12`<br>`ADMIN_CLE=UNE_CLE_SECRETE` (une suite de lettres et chiffres que toi seule connais) |

### Le lien admin

Les musiciens n'ont **jamais** rien à saisir : calendrier, inscription et partitions
restent libres d'accès, et tout le monde peut **ajouter** ou **modifier** une répétition ou un concert.
Seules les pages Admin (musiciens, setlists) sont réservées.

Pour y accéder, ouvre une fois sur chaque appareil (téléphone, ordinateur) :

```
https://COMPTE.alwaysdata.net/admin?cle=UNE_CLE_SECRETE
```

Le navigateur s'en souvient ensuite : le bouton « Admin » apparaît. Ne partage pas ce lien. Pour le changer, modifie `ADMIN_CLE`
dans le site et redémarre-le.

Enregistrer, puis ouvrir `https://COMPTE.alwaysdata.net` pour tester.
En cas de souci, les erreurs sont dans `~/admin/logs/uwsgi/`.

## 6 bis. Le nom de domaine `b12.audch.fr`

1. **Domaines > Ajouter un domaine** : `audch.fr`.
   - Acheté chez alwaysdata : rien d'autre à faire, les réglages DNS sont automatiques.
   - Acheté ailleurs : chez ce vendeur, remplacer les serveurs DNS par
     `dns1.alwaysdata.com` et `dns2.alwaysdata.com` (prise en compte en quelques heures).
2. **Web > Sites**, modifier le site du calendrier, et dans **Adresses** ajouter
   `b12.audch.fr` (garder `auch.alwaysdata.net` pendant les tests).
3. Le certificat HTTPS (le cadenas) est créé automatiquement par alwaysdata
   au bout de quelques minutes : vérifier dans **Web > SSL > Certificats**.
4. Le lien admin devient : `https://b12.audch.fr/admin?cle=TA_CLE_ADMIN`
   (à rouvrir une fois sur chaque appareil, car c'est une nouvelle adresse).

## Mettre à jour le site après une modification du code

```bash
cd ~/b12-calendar && git pull
~/b12-env/bin/pip install -r requirements.txt
```

Puis **Web > Sites > (le site) > Redémarrer**.

## 7. La bascule (quand tout est validé)

Compter 15 minutes. Remplacer `ADRESSE_NEON` et `ADRESSE_ALWAYSDATA` comme à l'étape 5.

**Attention :** l'étape 2 remplace tout ce qui a été saisi sur alwaysdata pendant les tests
(événements, inscriptions de test) par les vraies données de Neon. Les PDF ne sont pas touchés.

1. **Prévenir le groupe** : « Pas d'inscription sur le calendrier pendant 15 minutes. »

2. **Recopier les données à jour** (dans le terminal alwaysdata) :

   ```bash
   psql "ADRESSE_ALWAYSDATA" -c "TRUNCATE presences, partitions, morceaux, evenements, membres RESTART IDENTITY CASCADE"
   pg_dump --data-only --no-owner --no-privileges "ADRESSE_NEON" | psql "ADRESSE_ALWAYSDATA"
   ```

   Vérifier dans les lignes `COPY` que les nombres correspondent à peu près à ceux du premier essai
   (plus les nouvelles réponses).

3. **Vérifier** sur le nouveau site que les dernières inscriptions apparaissent.

4. **Mettre l'ancien site en pause** : sur Render, ouvrir le service, **Settings > Suspend Web Service**.
   Personne ne peut plus répondre sur l'ancien lien par erreur. C'est réversible (**Resume**).

5. **Envoyer le nouveau lien au groupe** : `https://b12.audch.fr`.

6. **Passer sur la version principale du code** : fusionner la pull request sur GitHub, puis dans le terminal :

   ```bash
   cd ~/b12-calendar && git checkout main && git pull
   ```

   et **Web > Sites > Redémarrer**.

7. Garder Render (suspendu) et Neon quelques semaines en secours, puis les supprimer.

## Sauvegardes

- **alwaysdata** sauvegarde chaque nuit les fichiers et la base, et garde
  7 jours de sauvegardes sur l'offre Small. Restauration : **Avancé > Restaurer une sauvegarde**.
- **Copie à garder soi-même** : **Admin > Télécharger une sauvegarde** donne un `.zip`
  (toutes les données + tous les PDF). À ranger sur son ordinateur ou son cloud,
  par exemple une fois par mois. Le fichier `LISEZMOI.txt` du zip explique comment
  tout remettre en place.
