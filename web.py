from flask import Flask, render_template, request, redirect, send_from_directory, send_file, url_for, g
from datetime import date,timedelta, datetime
from calendar import monthrange
from zoneinfo import ZoneInfo
from urllib.parse import quote
from db import get_connection
from psycopg import sql
from werkzeug.utils import secure_filename
import hmac
import tempfile
import zipfile
import secrets
import time
import locale
import os
import unicodedata






try:
    locale.setlocale(locale.LC_TIME, "fr_FR.UTF-8")
except locale.Error:
    locale.setlocale(locale.LC_TIME, "C")

months_fr = {
    1: "Janvier", 2: "Février", 3: "Mars", 4: "Avril",
    5: "Mai", 6: "Juin", 7: "Juillet", 8: "Août",
    9: "Septembre", 10: "Octobre", 11: "Novembre", 12: "Décembre"
}
days_fr = [
    "Lun.",
    "Mar.",
    "Mer.",
    "Jeu.",
    "Ven.",
    "Sam.",
    "Dim."
]

def format_date_short(date_str):
    d = datetime.strptime(date_str, "%Y-%m-%d")
    return f"{days_fr[d.weekday()]} {d.day:02d}"

def format_date_long(date_str):
    d = datetime.strptime(date_str, "%Y-%m-%d")
    return f"{days_fr[d.weekday()]} {d.day:02d} {months_fr[d.month]} {d.year}"

app = Flask(__name__)
app.jinja_env.globals.update(
    format_date_short=format_date_short,
    format_date_long=format_date_long
)


# --- Accès administratrice -------------------------------------------------
# Les musiciens n'ont jamais rien à saisir : ils utilisent le calendrier,
# l'ajout et la modification d'événements, l'inscription, la consultation
# et l'envoi de partitions librement. Seules les pages Admin (musiciens, setlists) sont
# réservées à qui a ouvert une fois le lien secret : /admin?cle=LA_CLE
# (la clé est la variable d'environnement ADMIN_CLE). Le navigateur s'en
# souvient ensuite, plus besoin du lien.
# Sans ADMIN_CLE (cas de Render aujourd'hui), tout reste ouvert comme avant.
ADMIN_CLE = os.environ.get("ADMIN_CLE", "")
COOKIE_ADMIN = "b12_admin"
PAGES_ADMIN = ("/admin",)


def est_admin():
    if not ADMIN_CLE:
        return True
    cle = request.cookies.get(COOKIE_ADMIN, "")
    return hmac.compare_digest(cle, ADMIN_CLE)


@app.context_processor
def variables_communes():
    return {"est_admin": est_admin()}


@app.before_request
def proteger_pages_admin():
    chemin = request.path
    page_admin = chemin.startswith(PAGES_ADMIN)
    if not page_admin or est_admin():
        return None

    # Première visite avec le lien secret : on mémorise l'accès.
    cle = request.args.get("cle", "")
    if cle and hmac.compare_digest(cle, ADMIN_CLE):
        reponse = redirect(chemin)
        reponse.set_cookie(
            COOKIE_ADMIN, ADMIN_CLE,
            max_age=10 * 365 * 24 * 3600,
            httponly=True, secure=request.is_secure, samesite="Lax"
        )
        return reponse

    return render_template("reserve_admin.html"), 403







def get_events():
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        SELECT id, date, heure, titre, type, lieu
        FROM evenements
        ORDER BY date
    """)

    rows = cursor.fetchall()
    conn.close()
    return rows






# Dossier où sont rangés les PDF (setlists et partitions).
# - Par défaut (Render) : static/img, comme avant.
# - Sur alwaysdata : variable d'environnement DOSSIER_FICHIERS, un dossier
#   hors du code, pour que les PDF ne soient jamais écrasés par une mise à jour.
DOSSIER_FICHIERS = os.environ.get(
    "DOSSIER_FICHIERS",
    os.path.join(app.static_folder, "img")
)
SETLIST_FOLDER = os.path.join(DOSSIER_FICHIERS, "setlists")
PARTITION_FOLDER = os.path.join(DOSSIER_FICHIERS, "partitions")
os.makedirs(SETLIST_FOLDER, exist_ok=True)
os.makedirs(PARTITION_FOLDER, exist_ok=True)


def get_setlist_filename(event_date):
    filename = f"setlist_{event_date.replace('-', '')}.pdf"
    if os.path.exists(os.path.join(SETLIST_FOLDER, filename)):
        return filename
    return None


@app.route("/fichiers/setlists/<path:filename>")
def fichier_setlist(filename):
    return send_from_directory(SETLIST_FOLDER, filename)


@app.route("/fichiers/partitions/<path:filename>")
def fichier_partition(filename):
    return send_from_directory(PARTITION_FOLDER, filename)


# Partitions envoyées en attente de confirmation (« remplacer l'ancienne ? »)
ATTENTE_FOLDER = os.path.join(DOSSIER_FICHIERS, "attente")
os.makedirs(ATTENTE_FOLDER, exist_ok=True)


def chemin_attente(jeton):
    if len(jeton) != 32 or any(c not in "0123456789abcdef" for c in jeton):
        return None
    return os.path.join(ATTENTE_FOLDER, f"{jeton}.pdf")


def nettoyer_attente():
    """Supprime les fichiers en attente oubliés depuis plus d'un jour."""
    limite = time.time() - 24 * 3600
    for nom in os.listdir(ATTENTE_FOLDER):
        chemin = os.path.join(ATTENTE_FOLDER, nom)
        if os.path.getmtime(chemin) < limite:
            os.remove(chemin)


def normalize_text(text):
    text = text.strip().lower()
    text = unicodedata.normalize("NFD", text)
    text = "".join(
        c for c in text
        if unicodedata.category(c) != "Mn"
    )
    return text


# --- Lieux ------------------------------------------------------------------
# Liste des lieux (nom court + adresse) gérée dans l'admin. Les événements
# gardent le nom du lieu en texte : un événement dont le lieu correspond à un
# nom de la liste (majuscules et accents ignorés) affiche un lien vers le plan.

def preparer_lieux():
    """Crée la table des lieux si besoin, préremplie avec les lieux déjà utilisés."""
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT to_regclass('lieux') AS existe")
        if cursor.fetchone()["existe"] is None:
            cursor.execute("""
                CREATE TABLE lieux (
                    id SERIAL PRIMARY KEY,
                    nom TEXT NOT NULL UNIQUE,
                    adresse TEXT NOT NULL DEFAULT ''
                )
            """)
            cursor.execute("""
                INSERT INTO lieux (nom)
                SELECT DISTINCT TRIM(lieu) FROM evenements
                WHERE lieu IS NOT NULL AND TRIM(lieu) != ''
                ON CONFLICT DO NOTHING
            """)
            conn.commit()
        conn.close()
    except Exception as erreur:
        app.logger.error("Préparation de la table des lieux impossible : %s", erreur)


def lieux_par_nom():
    """{nom normalisé: lieu}, lu une seule fois par page."""
    if "lieux" not in g:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT id, nom, adresse FROM lieux ORDER BY LOWER(nom)")
        g.lieux = {normalize_text(l["nom"]): l for l in cursor.fetchall()}
        conn.close()
    return g.lieux


def info_lieu(nom):
    """Le lieu de la liste qui porte ce nom, ou None."""
    if not nom:
        return None
    return lieux_par_nom().get(normalize_text(nom))


def lien_plan(adresse):
    return "https://www.google.com/maps/search/?api=1&query=" + quote(adresse)


app.jinja_env.globals.update(info_lieu=info_lieu, lien_plan=lien_plan)
preparer_lieux()








@app.route("/add", methods=["GET", "POST"])
def add():
    if request.method == "POST":
        date = request.form["date"]
        heure = request.form["heure"]
        type_event = request.form["type"]
        titre = request.form["titre"]
        lieu = request.form["lieu"]

        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            INSERT INTO evenements (date, heure, type, titre, lieu)
            VALUES (%s, %s, %s, %s, %s)
        """, (date, heure, type_event, titre, lieu))

        conn.commit()
        conn.close()

        return redirect("/")

    return render_template("add.html", lieux=lieux_par_nom().values())


@app.route("/edit/<int:id>", methods=["GET", "POST"])
def edit(id):
    conn = get_connection()
    cursor = conn.cursor()

    if request.method == "POST":
        date = request.form["date"]
        heure = request.form["heure"]
        type_event = request.form["type"]
        titre = request.form["titre"]
        lieu = request.form["lieu"]

        cursor.execute("""
            UPDATE evenements
            SET date = %s, heure = %s, type = %s, titre = %s, lieu = %s
            WHERE id = %s
        """, (date, heure, type_event, titre, lieu, id))

        conn.commit()
        conn.close()
        return redirect("/")

    cursor.execute("SELECT date, heure, type, titre, lieu FROM evenements WHERE id = %s", (id,))
    event = cursor.fetchone()
    conn.close()

    if not event:
        return redirect("/")

    return render_template("edit.html", event=event, id=id, lieux=lieux_par_nom().values())

@app.route("/delete/<int:id>", methods=["POST"])
def delete_event(id):
    conn = get_connection()
    cursor = conn.cursor()
    # Les réponses des musiciens sont supprimées avec (ON DELETE CASCADE)
    cursor.execute("DELETE FROM evenements WHERE id = %s RETURNING date", (id,))
    event = cursor.fetchone()
    conn.commit()
    conn.close()

    if event:
        return redirect(f"/?mois={event['date'][:7]}")
    return redirect("/")

# --- Abonnement aux agendas (format iCal) ---------------------------------
# Deux liens à ajouter dans Google Agenda, l'iPhone, Outlook… :
#   /agenda.ics             toutes les répétitions et tous les concerts
#   /agenda/<membre>.ics    seulement ceux où le musicien a répondu présent
FUSEAU = ZoneInfo("Europe/Paris")
DUREE_EVENEMENT = timedelta(hours=3)


def ical_texte(texte):
    texte = (texte or "").replace("\\", "\\\\")
    for avant, apres in ((";", "\\;"), (",", "\\,"), ("\r\n", "\\n"), ("\n", "\\n")):
        texte = texte.replace(avant, apres)
    return texte


def ical_plier(ligne):
    """Coupe les lignes de plus de 75 octets, comme l'exige le format iCal."""
    morceaux, courant = [], ""
    for c in ligne:
        if len((courant + c).encode("utf-8")) > (75 if not morceaux else 74):
            morceaux.append(courant)
            courant = c
        else:
            courant += c
    morceaux.append(courant)
    return "\r\n ".join(morceaux)


def generer_ical(events, nom_agenda):
    maintenant = datetime.now(ZoneInfo("UTC")).strftime("%Y%m%dT%H%M%SZ")
    lignes = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//B12 Big Band//Calendrier//FR",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{ical_texte(nom_agenda)}",
        "X-WR-TIMEZONE:Europe/Paris",
        "REFRESH-INTERVAL;VALUE=DURATION:PT6H",
        "X-PUBLISHED-TTL:PT6H",
    ]
    for e in events:
        try:
            jour = datetime.strptime(e["date"], "%Y-%m-%d")
        except (TypeError, ValueError):
            continue
        type_nom = "Concert" if e["type"] == "concert" else "Répétition"
        titre = f"{type_nom} B12"
        if e["titre"]:
            titre += f" – {e['titre']}"

        lignes += ["BEGIN:VEVENT", f"UID:evenement-{e['id']}@b12-calendrier"]
        lignes.append(f"DTSTAMP:{maintenant}")
        try:
            heure = datetime.strptime(e["heure"] or "", "%H:%M").time()
            debut = datetime.combine(jour.date(), heure, tzinfo=FUSEAU)
            fin = debut + DUREE_EVENEMENT
            lignes.append("DTSTART:" + debut.astimezone(ZoneInfo("UTC")).strftime("%Y%m%dT%H%M%SZ"))
            lignes.append("DTEND:" + fin.astimezone(ZoneInfo("UTC")).strftime("%Y%m%dT%H%M%SZ"))
        except ValueError:
            # Pas d'heure : événement sur la journée entière
            lignes.append("DTSTART;VALUE=DATE:" + jour.strftime("%Y%m%d"))
            lignes.append("DTEND;VALUE=DATE:" + (jour + timedelta(days=1)).strftime("%Y%m%d"))
        lignes.append(f"SUMMARY:{ical_texte(titre)}")
        if e["lieu"]:
            lieu = info_lieu(e["lieu"])
            texte_lieu = e["lieu"]
            if lieu and lieu["adresse"]:
                texte_lieu += ", " + lieu["adresse"]
            lignes.append(f"LOCATION:{ical_texte(texte_lieu)}")
        lignes.append("DESCRIPTION:" + ical_texte(
            "Réponds présent ou absent sur " + url_for("inscription", _external=True, _scheme="https")
        ))
        lignes.append("END:VEVENT")
    lignes.append("END:VCALENDAR")

    corps = "\r\n".join(ical_plier(l) for l in lignes) + "\r\n"
    return app.response_class(
        corps,
        mimetype="text/calendar",
        headers={"Content-Disposition": "inline; filename=b12.ics"}
    )


def liens_abonnement(chemin):
    """Les trois façons d'ajouter un agenda : lien direct, iPhone/Mac, Google."""
    adresse = request.host + chemin
    webcal = "webcal://" + adresse
    return {
        "https": "https://" + adresse,
        "webcal": webcal,
        "google": "https://calendar.google.com/calendar/r?cid=" + quote(webcal, safe=""),
    }


@app.route("/agenda.ics")
def agenda_tous():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT id, date, heure, titre, type, lieu
        FROM evenements
        ORDER BY date, heure
    """)
    events = cursor.fetchall()
    conn.close()
    return generer_ical(events, "B12 Big Band")


@app.route("/agenda/<int:membre_id>.ics")
def agenda_membre(membre_id):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT e.id, e.date, e.heure, e.titre, e.type, e.lieu
        FROM evenements e
        JOIN presences p ON p.evenement_id = e.id
        WHERE p.membre_id = %s AND p.statut = 'present'
        ORDER BY e.date, e.heure
    """, (membre_id,))
    events = cursor.fetchall()
    conn.close()
    return generer_ical(events, "B12 – mes présences")


@app.route("/presence", methods=["POST"])
def presence():

    event_id = request.form["event_id"]
    membre_id = request.form["membre_id"]
    statut = request.form["statut"]

    if statut not in ["present", "absent", "pending"]:
        return "Statut invalide", 400

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        INSERT INTO presences (membre_id, evenement_id, statut)
        VALUES (%s, %s, %s)
        ON CONFLICT(membre_id, evenement_id)
        DO UPDATE SET statut = excluded.statut
    """, (membre_id, event_id, statut))

    conn.commit()
    conn.close()

    return redirect("/")

@app.route("/inscription")
def inscription():
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT id, nom, status FROM membres ORDER BY LOWER(nom)")
    membres = cursor.fetchall()

    conn.close()

    return render_template("choix_membre.html", membres=membres)

@app.route("/inscription/membre")
def inscription_membre():

    membre_id = request.args.get("membre_id")

    if not membre_id:
        return redirect("/inscription")

    return redirect(f"/inscription/membre/{membre_id}")

@app.route("/inscription/membre/<int:membre_id>")
def inscription_membre_detail(membre_id):

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT * FROM membres WHERE id = %s", (membre_id,))
    membre = cursor.fetchone()

    today = date.today()

    cursor.execute("""
        SELECT id, date, heure, titre, type, lieu
        FROM evenements
        WHERE date >= %s
        ORDER BY date, heure
    """, (str(today),))

    events = cursor.fetchall()

    # récupérer les réponses existantes
    cursor.execute("""
        SELECT evenement_id, statut
        FROM presences
        WHERE membre_id = %s
    """, (membre_id,))

    presences = {row["evenement_id"]: row["statut"] for row in cursor.fetchall()}

    conn.close()

    return render_template(
        "inscription.html",
        membre=membre,
        events=events,
        presences=presences,
        liens_agenda=[
            ("Toutes les répétitions et concerts", liens_abonnement(url_for("agenda_tous"))),
            ("Seulement ceux où je suis présent.e",
             liens_abonnement(url_for("agenda_membre", membre_id=membre_id))),
        ]
    )

@app.route("/inscription", methods=["POST"])
def inscription_post():

    event_id = request.form["event_id"]
    membre_id = request.form["membre_id"]
    statut = request.form["statut"]

    if statut not in ["present", "absent", "pending"]:
        return "Statut invalide", 400

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        INSERT INTO presences (membre_id, evenement_id, statut)
        VALUES (%s, %s, %s)
        ON CONFLICT(membre_id, evenement_id)
        DO UPDATE SET statut = excluded.statut
    """, (membre_id, event_id, statut))

    conn.commit()
    conn.close()

    return redirect(f"/inscription/membre/{membre_id}")

@app.route("/partitions",methods=["GET","POST"])
def partitions():

    conn = get_connection()
    cursor = conn.cursor()

    if request.method == "POST":

        titre = request.form.get("titre", "").strip()
        instrument = request.form.get("instrument", "").strip()
        file = request.files.get("fichier")
        titre_normalise = normalize_text(titre)

        if not titre or not instrument or not file:
            conn.close()
            return redirect("/partitions")

        # Vérifie que le fichier est bien un PDF
        if not file.filename.lower().endswith(".pdf"):
            conn.close()
            return redirect("/partitions")

        # Cherche si le morceau existe déjà
        cursor.execute("SELECT id, titre FROM morceaux")
        morceaux_existants = cursor.fetchall()
        morceau = None
        for m in morceaux_existants:
            if normalize_text(m["titre"]) == titre_normalise:
                morceau = m
                break
        if morceau:
            morceau_id = morceau["id"]
        else:
            cursor.execute(
                "INSERT INTO morceaux (titre) VALUES (%s) RETURNING id",
                (titre,)
            )
            morceau_id = cursor.fetchone()["id"]


        # Cherche si une partition existe déjà pour ce morceau et cet instrument
        cursor.execute("""
            SELECT id
            FROM partitions
            WHERE morceau_id = %s AND instrument = %s
        """, (morceau_id, instrument))
        
        partition = cursor.fetchone()
        
        if partition:
            # La partition existe déjà : on garde le nouveau fichier de côté
            # et on demande au musicien s'il veut remplacer l'ancienne.
            conn.close()
            nettoyer_attente()
            jeton = secrets.token_hex(16)
            file.save(os.path.join(ATTENTE_FOLDER, f"{jeton}.pdf"))
            return render_template(
                "partition_existe.html",
                titre=morceau["titre"],
                instrument=instrument,
                partition_id=partition["id"],
                fichier_actuel=f"partition_{morceau_id}_{partition['id']}.pdf",
                jeton=jeton
            )

        else:
            # Crée d'abord la partition pour obtenir son ID
            cursor.execute("""
                INSERT INTO partitions (morceau_id, instrument, fichier)
                VALUES (%s, %s, %s)
                RETURNING id
            """, (morceau_id, instrument, ""))
        
            partition_id = cursor.fetchone()["id"]
        
            # Nom du fichier basé sur l'ID de la partition
            filename = f"partition_{morceau_id}_{partition_id}.pdf"        
            filepath = os.path.join(PARTITION_FOLDER, filename)
            file.save(filepath)
        
            cursor.execute("""
                UPDATE partitions
                SET fichier = %s
                WHERE id = %s
            """, (filename, partition_id))

        conn.commit()
        conn.close()

        return redirect("/partitions")

    # Instruments des musiciens actifs
    cursor.execute("""
        SELECT instruments
        FROM membres
        WHERE status = 'active'
          AND instruments IS NOT NULL
          AND instruments != ''
    """)

    rows = cursor.fetchall()

    instruments = set()

    for row in rows:
        for instrument in row["instruments"].split(","):
            instrument = instrument.strip()
            if instrument:
                instruments.add(instrument)

    instruments = sorted(instruments)

    # Morceaux et partitions existantes
    cursor.execute("""
        SELECT
            morceaux.id AS morceau_id,
            morceaux.titre,
            partitions.instrument,
            partitions.fichier
        FROM morceaux
        LEFT JOIN partitions
            ON partitions.morceau_id = morceaux.id
        ORDER BY LOWER(morceaux.titre), partitions.instrument
    """)

    morceaux = cursor.fetchall()

    conn.close()

    return render_template(
        "partitions.html",
        instruments=instruments,
        morceaux=morceaux,
        # Pour le menu déroulant : ordre alphabétique, accents et
        # majuscules ignorés (« Été » se range avec les E)
        morceaux_tries=sorted(
            {m["morceau_id"]: m["titre"] for m in morceaux}.items(),
            key=lambda paire: normalize_text(paire[1])
        ),
        partitions_par_instrument=regrouper_par_instrument(morceaux)
    )


def nom_de_fichier(texte):
    """Un nom lisible et sans caractères gênants pour un fichier du zip."""
    texte = unicodedata.normalize("NFC", texte or "").strip()
    return "".join(c if c.isalnum() or c in " -_'().," else "_" for c in texte)[:80] or "sans titre"


def envoyer_zip(partitions, nom_zip):
    """partitions : [(nom dans le zip, fichier sur le disque)]"""
    tampon = tempfile.SpooledTemporaryFile(max_size=20 * 1024 * 1024)
    deja = set()
    with zipfile.ZipFile(tampon, "w", zipfile.ZIP_DEFLATED) as archive:
        for nom, fichier in partitions:
            chemin = os.path.join(PARTITION_FOLDER, os.path.basename(fichier or ""))
            if not fichier or not os.path.isfile(chemin):
                continue
            nom_final, n = f"{nom}.pdf", 2
            while nom_final in deja:
                nom_final, n = f"{nom} ({n}).pdf", n + 1
            deja.add(nom_final)
            archive.write(chemin, nom_final)
    tampon.seek(0)
    return send_file(
        tampon, mimetype="application/zip",
        as_attachment=True, download_name=f"{nom_de_fichier(nom_zip)}.zip"
    )


@app.route("/partitions/zip/morceau/<int:morceau_id>")
def zip_morceau(morceau_id):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT titre FROM morceaux WHERE id = %s", (morceau_id,))
    morceau = cursor.fetchone()
    cursor.execute(
        "SELECT instrument, fichier FROM partitions WHERE morceau_id = %s", (morceau_id,)
    )
    partitions = cursor.fetchall()
    conn.close()
    if not morceau:
        return redirect("/partitions")
    titre = morceau["titre"]
    return envoyer_zip(
        [(nom_de_fichier(f"{titre} - {p['instrument']}"), p["fichier"]) for p in partitions],
        titre
    )


@app.route("/partitions/zip/instrument")
def zip_instrument():
    instrument = request.args.get("nom", "").strip()
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT morceaux.titre, partitions.fichier
        FROM partitions JOIN morceaux ON morceaux.id = partitions.morceau_id
        WHERE partitions.instrument = %s
    """, (instrument,))
    partitions = cursor.fetchall()
    conn.close()
    if not instrument or not partitions:
        return redirect("/partitions")
    return envoyer_zip(
        [(nom_de_fichier(f"{p['titre']} - {instrument}"), p["fichier"]) for p in partitions],
        f"Partitions {instrument}"
    )


def regrouper_par_instrument(morceaux):
    """[(instrument, [(titre, fichier), ...]), ...] trié par ordre alphabétique."""
    par_instrument = {}
    for m in morceaux:
        if m["instrument"] and m["fichier"]:
            par_instrument.setdefault(m["instrument"], []).append((m["titre"], m["fichier"]))
    return [
        (instrument, sorted(liste, key=lambda t: normalize_text(t[0])))
        for instrument, liste in sorted(par_instrument.items(), key=lambda t: normalize_text(t[0]))
    ]


@app.route("/partitions/remplacer", methods=["POST"])
def remplacer_partition():
    jeton = request.form.get("jeton", "")
    partition_id = request.form.get("partition_id", type=int)
    attente = chemin_attente(jeton)

    if not attente or not partition_id or not os.path.exists(attente):
        return redirect("/partitions")

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT morceau_id FROM partitions WHERE id = %s", (partition_id,)
    )
    partition = cursor.fetchone()
    if not partition:
        conn.close()
        os.remove(attente)
        return redirect("/partitions")

    filename = f"partition_{partition['morceau_id']}_{partition_id}.pdf"
    os.replace(attente, os.path.join(PARTITION_FOLDER, filename))
    cursor.execute("""
        UPDATE partitions
        SET fichier = %s,
            date_ajout = CURRENT_TIMESTAMP
        WHERE id = %s
    """, (filename, partition_id))
    conn.commit()
    conn.close()

    return redirect("/partitions")


@app.route("/partitions/annuler", methods=["POST"])
def annuler_partition():
    attente = chemin_attente(request.form.get("jeton", ""))
    if attente and os.path.exists(attente):
        os.remove(attente)
    return redirect("/partitions")


@app.route("/membres")
def membres():
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT * FROM membres ORDER BY LOWER(nom)")
    membres = cursor.fetchall()

    conn.close()

    return render_template("membres.html", membres=membres)

@app.route("/admin")
def admin():
    return render_template("admin.html")

@app.route("/admin/membres")
def admin_membres():

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        SELECT *
        FROM membres
        ORDER BY LOWER(nom)
    """)

    membres = cursor.fetchall()

    conn.close()

    return render_template("admin_membres.html", membres=membres)

@app.route("/admin/membres/add", methods=["POST"])
def add_member():

    nom = request.form.get("nom","").strip()
    instruments = request.form.get("instruments","").strip()
    status = request.form.get("status","active").strip()

    if not nom:
        return redirect("/admin/membres")

    if status not in ["active", "guest", "former"]:
        status = "active"

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        INSERT INTO membres (nom, instruments, status)
        VALUES (%s, %s, %s)
    """, (nom, instruments, status))

    conn.commit()
    conn.close()

    return redirect("/admin/membres")

@app.route("/admin/membres/update/<int:id>", methods=["POST"])
def update_member(id):

    nom = request.form["nom"].strip()
    instruments = request.form["instruments"].strip()
    status = request.form["status"].strip()

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        UPDATE membres
        SET nom = %s, instruments = %s, status = %s
        WHERE id = %s
    """, (nom, instruments, status, id))

    conn.commit()
    conn.close()

    return redirect("/admin/membres")

@app.route("/admin/membres/delete/<int:id>", methods=["POST"])
def delete_member(id):

    conn = get_connection()
    cursor = conn.cursor()

    # On supprime d'abord les présences liées
    cursor.execute("DELETE FROM presences WHERE membre_id = %s", (id,))

    # Puis le membre
    cursor.execute("DELETE FROM membres WHERE id = %s", (id,))

    conn.commit()
    conn.close()

    return redirect("/admin/membres")

@app.route("/admin/morceaux")
def admin_morceaux():

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT id, titre FROM morceaux ORDER BY LOWER(titre)")
    morceaux = cursor.fetchall()
    cursor.execute("""
        SELECT id, morceau_id, instrument, fichier
        FROM partitions
        ORDER BY instrument
    """)
    partitions_par_morceau = {}
    for p in cursor.fetchall():
        partitions_par_morceau.setdefault(p["morceau_id"], []).append(p)
    conn.close()

    return render_template(
        "admin_morceaux.html",
        morceaux=morceaux,
        partitions_par_morceau=partitions_par_morceau,
        erreur=request.args.get("erreur")
    )


def supprimer_fichier_partition(fichier):
    if fichier:
        chemin = os.path.join(PARTITION_FOLDER, os.path.basename(fichier))
        if os.path.exists(chemin):
            os.remove(chemin)


@app.route("/admin/morceaux/delete/<int:id>", methods=["POST"])
def delete_morceau(id):

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT fichier FROM partitions WHERE morceau_id = %s", (id,))
    fichiers = [p["fichier"] for p in cursor.fetchall()]
    # Les partitions liées sont supprimées avec le morceau (ON DELETE CASCADE)
    cursor.execute("DELETE FROM morceaux WHERE id = %s", (id,))
    conn.commit()
    conn.close()

    for fichier in fichiers:
        supprimer_fichier_partition(fichier)

    return redirect("/admin/morceaux")


@app.route("/admin/partitions/delete/<int:id>", methods=["POST"])
def delete_partition(id):

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM partitions WHERE id = %s RETURNING fichier", (id,))
    partition = cursor.fetchone()
    conn.commit()
    conn.close()

    if partition:
        supprimer_fichier_partition(partition["fichier"])

    return redirect("/admin/morceaux")


@app.route("/admin/partitions/move/<int:id>", methods=["POST"])
def move_partition(id):

    cible_id = request.form.get("morceau_id", type=int)
    if not cible_id:
        return redirect("/admin/morceaux")

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute(
        "SELECT id, morceau_id, instrument, fichier FROM partitions WHERE id = %s",
        (id,)
    )
    partition = cursor.fetchone()
    cursor.execute("SELECT id, titre FROM morceaux WHERE id = %s", (cible_id,))
    cible = cursor.fetchone()

    if not partition or not cible or partition["morceau_id"] == cible_id:
        conn.close()
        return redirect("/admin/morceaux")

    cursor.execute("""
        SELECT id FROM partitions
        WHERE morceau_id = %s AND instrument = %s
    """, (cible_id, partition["instrument"]))
    if cursor.fetchone():
        conn.close()
        return redirect(url_for(
            "admin_morceaux",
            erreur=f"« {cible['titre']} » a déjà une partition de "
                   f"{partition['instrument']}. Supprime l'une des deux d'abord."
        ))

    # Le nom du fichier contient le numéro du morceau : on le renomme aussi
    nouveau = f"partition_{cible_id}_{id}.pdf"
    ancien_chemin = os.path.join(PARTITION_FOLDER, os.path.basename(partition["fichier"] or ""))
    if partition["fichier"] and os.path.exists(ancien_chemin):
        os.replace(ancien_chemin, os.path.join(PARTITION_FOLDER, nouveau))

    cursor.execute(
        "UPDATE partitions SET morceau_id = %s, fichier = %s WHERE id = %s",
        (cible_id, nouveau, id)
    )
    conn.commit()
    conn.close()

    return redirect("/admin/morceaux")

@app.route("/admin/morceaux/update/<int:id>", methods=["POST"])
def update_morceau(id):

    titre = request.form.get("titre", "").strip()
    if not titre:
        return redirect("/admin/morceaux")

    conn = get_connection()
    cursor = conn.cursor()

    # Refuse un titre déjà pris par un autre morceau (majuscules et accents ignorés)
    cursor.execute("SELECT id, titre FROM morceaux WHERE id != %s", (id,))
    for autre in cursor.fetchall():
        if normalize_text(autre["titre"]) == normalize_text(titre):
            conn.close()
            return redirect(url_for(
                "admin_morceaux",
                erreur=f"« {titre} » existe déjà sous le nom « {autre['titre']} »."
            ))

    cursor.execute("UPDATE morceaux SET titre = %s WHERE id = %s", (titre, id))
    conn.commit()
    conn.close()

    return redirect("/admin/morceaux")

# --- Ajout groupé de partitions (admin) -----------------------------------
def instruments_actifs(cursor):
    cursor.execute("""
        SELECT instruments FROM membres
        WHERE status = 'active' AND instruments IS NOT NULL AND instruments != ''
    """)
    instruments = set()
    for row in cursor.fetchall():
        for instrument in row["instruments"].split(","):
            if instrument.strip():
                instruments.add(instrument.strip())
    return sorted(instruments, key=normalize_text)


def liste_instruments(instruments, existantes):
    """Instruments des musiciens actifs + ceux qui ont déjà une partition."""
    return sorted(set(instruments) | set(existantes), key=normalize_text)


def existantes_apres(morceau_id):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT instrument, fichier FROM partitions WHERE morceau_id = %s", (morceau_id,)
    )
    existantes = {p["instrument"]: p["fichier"] for p in cursor.fetchall()}
    conn.close()
    return existantes


@app.route("/admin/partitions", methods=["GET", "POST"])
def admin_ajout_partitions():
    conn = get_connection()
    cursor = conn.cursor()
    instruments = instruments_actifs(cursor)
    cursor.execute("SELECT titre FROM morceaux")
    titres = sorted((m["titre"] for m in cursor.fetchall()), key=normalize_text)

    if request.method == "GET":
        # Étape 1 : choisir le morceau ; étape 2 : voir ce qui existe déjà
        titre = request.args.get("morceau", "").strip()
        existantes = {}
        morceau_trouve = None
        if titre:
            cursor.execute("SELECT id, titre FROM morceaux")
            morceau_trouve = next(
                (m for m in cursor.fetchall()
                 if normalize_text(m["titre"]) == normalize_text(titre)),
                None
            )
            if morceau_trouve:
                titre = morceau_trouve["titre"]
                cursor.execute(
                    "SELECT instrument, fichier FROM partitions WHERE morceau_id = %s",
                    (morceau_trouve["id"],)
                )
                existantes = {p["instrument"]: p["fichier"] for p in cursor.fetchall()}
        conn.close()
        return render_template(
            "admin_partitions.html", titres=titres,
            instruments=liste_instruments(instruments, existantes),
            titre=titre, existantes=existantes,
            nouveau=bool(titre) and morceau_trouve is None
        )

    titre = request.form.get("titre", "").strip()

    # Les fichiers envoyés, ligne par ligne (une ligne = un instrument)
    envois, refuses = [], []
    for champ, fichier in request.files.items():
        if not champ.startswith("fichier::"):
            continue
        instrument = champ[len("fichier::"):].strip()
        if not instrument or not fichier.filename:
            continue
        if not fichier.filename.lower().endswith(".pdf"):
            refuses.append(instrument)
            continue
        envois.append((instrument, fichier))

    if not titre or not envois:
        conn.close()
        return redirect(url_for("admin_ajout_partitions", morceau=titre))

    # Morceau existant (majuscules et accents ignorés) ou nouveau
    cursor.execute("SELECT id, titre FROM morceaux")
    morceau = next(
        (m for m in cursor.fetchall() if normalize_text(m["titre"]) == normalize_text(titre)),
        None
    )
    if morceau is None:
        cursor.execute(
            "INSERT INTO morceaux (titre) VALUES (%s) RETURNING id, titre", (titre,)
        )
        morceau = cursor.fetchone()

    # Un fichier choisi sur la ligne d'un instrument qui a déjà sa partition
    # la remplace : la page montre clairement lesquelles existent.
    ajoutees, remplacees = [], []
    for instrument, fichier in envois:
        cursor.execute(
            "SELECT id FROM partitions WHERE morceau_id = %s AND instrument = %s",
            (morceau["id"], instrument)
        )
        existante = cursor.fetchone()
        if existante:
            partition_id = existante["id"]
            remplacees.append(instrument)
        else:
            cursor.execute("""
                INSERT INTO partitions (morceau_id, instrument, fichier)
                VALUES (%s, %s, '') RETURNING id
            """, (morceau["id"], instrument))
            partition_id = cursor.fetchone()["id"]
            ajoutees.append(instrument)

        nom = f"partition_{morceau['id']}_{partition_id}.pdf"
        fichier.save(os.path.join(PARTITION_FOLDER, nom))
        cursor.execute("""
            UPDATE partitions SET fichier = %s, date_ajout = CURRENT_TIMESTAMP
            WHERE id = %s
        """, (nom, partition_id))

    conn.commit()
    conn.close()

    return render_template(
        "admin_partitions.html", titres=titres,
        instruments=liste_instruments(instruments, existantes_apres(morceau["id"])),
        titre=morceau["titre"], existantes=existantes_apres(morceau["id"]),
        resultat={
            "titre": morceau["titre"],
            "ajoutees": ajoutees,
            "remplacees": remplacees,
            "refuses": refuses,
        }
    )


@app.route("/admin/partitions/instrument", methods=["GET", "POST"])
def admin_ajout_partitions_instrument():
    """Même chose que l'ajout par morceau, mais pour un instrument :
    tous les morceaux sont listés, avec ✅ ou — pour cet instrument."""
    conn = get_connection()
    cursor = conn.cursor()
    instruments = set(instruments_actifs(cursor))
    cursor.execute("SELECT DISTINCT instrument FROM partitions WHERE instrument != ''")
    instruments |= {p["instrument"] for p in cursor.fetchall()}
    instruments = sorted(instruments, key=normalize_text)

    instrument = (request.form.get("instrument") if request.method == "POST"
                  else request.args.get("instrument", "")).strip()
    # Instrument déjà connu (majuscules et accents ignorés) ou nouveau
    instrument = next(
        (i for i in instruments if normalize_text(i) == normalize_text(instrument)),
        instrument
    )

    resultat = None
    if request.method == "POST" and instrument:
        ajoutees, remplacees, refuses = [], [], []
        for champ, fichier in request.files.items():
            if not champ.startswith("fichier::") or not fichier.filename:
                continue
            try:
                morceau_id = int(champ[len("fichier::"):])
            except ValueError:
                continue
            cursor.execute("SELECT id, titre FROM morceaux WHERE id = %s", (morceau_id,))
            morceau = cursor.fetchone()
            if not morceau:
                continue
            if not fichier.filename.lower().endswith(".pdf"):
                refuses.append(morceau["titre"])
                continue

            cursor.execute(
                "SELECT id FROM partitions WHERE morceau_id = %s AND instrument = %s",
                (morceau_id, instrument)
            )
            existante = cursor.fetchone()
            if existante:
                partition_id = existante["id"]
                remplacees.append(morceau["titre"])
            else:
                cursor.execute("""
                    INSERT INTO partitions (morceau_id, instrument, fichier)
                    VALUES (%s, %s, '') RETURNING id
                """, (morceau_id, instrument))
                partition_id = cursor.fetchone()["id"]
                ajoutees.append(morceau["titre"])

            nom = f"partition_{morceau_id}_{partition_id}.pdf"
            fichier.save(os.path.join(PARTITION_FOLDER, nom))
            cursor.execute("""
                UPDATE partitions SET fichier = %s, date_ajout = CURRENT_TIMESTAMP
                WHERE id = %s
            """, (nom, partition_id))
        conn.commit()
        resultat = {
            "instrument": instrument,
            "ajoutees": sorted(ajoutees, key=normalize_text),
            "remplacees": sorted(remplacees, key=normalize_text),
            "refuses": refuses,
        }

    morceaux = []
    if instrument:
        cursor.execute("""
            SELECT m.id, m.titre, p.fichier
            FROM morceaux m
            LEFT JOIN partitions p
                   ON p.morceau_id = m.id AND p.instrument = %s AND p.fichier != ''
        """, (instrument,))
        morceaux = sorted(cursor.fetchall(), key=lambda m: normalize_text(m["titre"]))
    conn.close()

    return render_template(
        "admin_partitions_instrument.html",
        instruments=instruments, instrument=instrument,
        nouveau=bool(instrument) and instrument not in instruments,
        morceaux=morceaux, resultat=resultat
    )


@app.route("/admin/partitions/manquantes")
def admin_partitions_manquantes():
    """Pour chaque instrument joué par un musicien actif,
    la liste des morceaux qui n'ont pas encore sa partition."""
    conn = get_connection()
    cursor = conn.cursor()
    instruments = instruments_actifs(cursor)
    cursor.execute("SELECT id, titre FROM morceaux")
    morceaux = sorted(cursor.fetchall(), key=lambda m: normalize_text(m["titre"]))
    cursor.execute("SELECT morceau_id, instrument FROM partitions WHERE fichier != ''")
    presentes = {(p["morceau_id"], normalize_text(p["instrument"])) for p in cursor.fetchall()}
    conn.close()

    manquantes = [
        (instrument, [m["titre"] for m in morceaux
                      if (m["id"], normalize_text(instrument)) not in presentes])
        for instrument in instruments
    ]
    return render_template(
        "admin_manquantes.html", manquantes=manquantes, nb_morceaux=len(morceaux)
    )


@app.route("/admin/lieux")
def admin_lieux():
    return render_template(
        "admin_lieux.html",
        lieux=lieux_par_nom().values(),
        erreur=request.args.get("erreur")
    )


def nom_lieu_deja_pris(cursor, nom, sauf_id=None):
    cursor.execute("SELECT id, nom FROM lieux")
    for l in cursor.fetchall():
        if l["id"] != sauf_id and normalize_text(l["nom"]) == normalize_text(nom):
            return l["nom"]
    return None


@app.route("/admin/lieux/add", methods=["POST"])
def add_lieu():
    nom = request.form.get("nom", "").strip()
    adresse = request.form.get("adresse", "").strip()
    if not nom:
        return redirect("/admin/lieux")

    conn = get_connection()
    cursor = conn.cursor()
    existant = nom_lieu_deja_pris(cursor, nom)
    if existant:
        conn.close()
        return redirect(url_for("admin_lieux", erreur=f"Le lieu « {existant} » existe déjà."))
    cursor.execute("INSERT INTO lieux (nom, adresse) VALUES (%s, %s)", (nom, adresse))
    conn.commit()
    conn.close()
    return redirect("/admin/lieux")


@app.route("/admin/lieux/update/<int:id>", methods=["POST"])
def update_lieu(id):
    nom = request.form.get("nom", "").strip()
    adresse = request.form.get("adresse", "").strip()
    if not nom:
        return redirect("/admin/lieux")

    conn = get_connection()
    cursor = conn.cursor()
    existant = nom_lieu_deja_pris(cursor, nom, sauf_id=id)
    if existant:
        conn.close()
        return redirect(url_for("admin_lieux", erreur=f"Le lieu « {existant} » existe déjà."))

    cursor.execute("SELECT nom FROM lieux WHERE id = %s", (id,))
    ancien = cursor.fetchone()
    if not ancien:
        conn.close()
        return redirect("/admin/lieux")

    cursor.execute("UPDATE lieux SET nom = %s, adresse = %s WHERE id = %s", (nom, adresse, id))

    # Si le nom change, les événements qui utilisaient l'ancien nom suivent
    if nom != ancien["nom"]:
        cursor.execute("SELECT id, lieu FROM evenements WHERE lieu IS NOT NULL")
        a_renommer = [
            e["id"] for e in cursor.fetchall()
            if normalize_text(e["lieu"]) == normalize_text(ancien["nom"])
        ]
        if a_renommer:
            cursor.execute(
                "UPDATE evenements SET lieu = %s WHERE id = ANY(%s)", (nom, a_renommer)
            )

    conn.commit()
    conn.close()
    return redirect("/admin/lieux")


@app.route("/admin/lieux/delete/<int:id>", methods=["POST"])
def delete_lieu(id):
    # Les événements gardent le nom du lieu, seul le lien vers le plan disparaît
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM lieux WHERE id = %s", (id,))
    conn.commit()
    conn.close()
    return redirect("/admin/lieux")


# --- Sauvegarde téléchargeable ---------------------------------------------
# Un fichier .zip avec toutes les données (donnees.sql) et tous les PDF.
# Restauration : voir LISEZMOI.txt dans le zip.
TABLES_SAUVEGARDE = ["membres", "evenements", "lieux", "morceaux", "partitions", "presences"]
TABLES_AVEC_ID = ["membres", "evenements", "lieux", "morceaux", "partitions"]

LISEZMOI_SAUVEGARDE = """Sauvegarde du calendrier B12 du {date}

Contenu :
  donnees.sql   musiciens, evenements, reponses, lieux, morceaux, partitions
  setlists/     les PDF des setlists
  partitions/   les PDF des partitions

Pour tout remettre dans une base vide (terminal alwaysdata) :
  psql "ADRESSE_BASE" -f ~/b12-calendar/schema.sql
  psql "ADRESSE_BASE" -f donnees.sql
puis copier setlists/ et partitions/ dans le dossier DOSSIER_FICHIERS
(par exemple ~/donnees-b12/).
"""


def exporter_sql(conn):
    cursor = conn.cursor()
    lignes = ["-- Sauvegarde du calendrier B12", "BEGIN;"]
    for table in TABLES_SAUVEGARDE:
        cursor.execute(
            sql.SQL("SELECT * FROM {} ORDER BY 1").format(sql.Identifier(table))
        )
        for row in cursor.fetchall():
            lignes.append(sql.SQL("INSERT INTO {} ({}) VALUES ({});").format(
                sql.Identifier(table),
                sql.SQL(", ").join(sql.Identifier(c) for c in row.keys()),
                sql.SQL(", ").join(sql.Literal(v) for v in row.values()),
            ).as_string(conn))
    for table in TABLES_AVEC_ID:
        lignes.append(
            f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), "
            f"COALESCE((SELECT MAX(id) FROM {table}), 1));"
        )
    lignes.append("COMMIT;")
    return "\n".join(lignes) + "\n"


@app.route("/admin/sauvegarde")
def telecharger_sauvegarde():
    conn = get_connection()
    donnees = exporter_sql(conn)
    conn.close()

    aujourdhui = date.today().isoformat()
    # Un seul fichier temporaire, réécrit à chaque téléchargement
    # (hors des dossiers publics, et sans accumulation)
    chemin_zip = os.path.join(tempfile.gettempdir(), "b12-sauvegarde.zip")
    with zipfile.ZipFile(chemin_zip, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("LISEZMOI.txt", LISEZMOI_SAUVEGARDE.format(date=aujourdhui))
        archive.writestr("donnees.sql", donnees)
        for dossier, nom in ((SETLIST_FOLDER, "setlists"), (PARTITION_FOLDER, "partitions")):
            for pdf in sorted(os.listdir(dossier)):
                chemin = os.path.join(dossier, pdf)
                if os.path.isfile(chemin):
                    archive.write(chemin, f"{nom}/{pdf}")

    return send_file(
        chemin_zip,
        mimetype="application/zip",
        as_attachment=True,
        download_name=f"sauvegarde-b12-{aujourdhui}.zip",
        max_age=0,
    )


@app.route("/admin/setlists")
def admin_setlists():

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        SELECT id, date, heure, titre, lieu
        FROM evenements
        WHERE type = 'concert'
        ORDER BY date DESC, heure DESC
    """)

    concerts = cursor.fetchall()
    conn.close()

    for concert in concerts:
        concert["setlist_filename"] = get_setlist_filename(concert["date"])

    return render_template(
        "admin_setlists.html",
        concerts=concerts
    )

@app.route("/admin/setlists/upload/<int:event_id>", methods=["POST"])
def upload_setlist(event_id):

    file = request.files.get("setlist")

    if not file or not file.filename:
        return redirect("/admin/setlists")

    if not file.filename.lower().endswith(".pdf"):
        return redirect("/admin/setlists")

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        SELECT date
        FROM evenements
        WHERE id = %s AND type = 'concert'
    """, (event_id,))

    event = cursor.fetchone()
    conn.close()

    if not event:
        return redirect("/admin/setlists")

    filename = f"setlist_{event['date'].replace('-','')}.pdf" 
    filepath = os.path.join(SETLIST_FOLDER, filename)

    file.save(filepath)

    return redirect("/admin/setlists")


@app.route("/")
def index():
    filtre = request.args.get("filtre", "tout")
    mois = request.args.get("mois")
    today = date.today()
    if mois and "-" in mois:
        year, month = map(int, mois.split("-"))
    else:
        year, month = today.year, today.month
    start = date(year, month, 1)
    end = date(year, month, monthrange(year, month)[1])

    conn = get_connection()
    cursor = conn.cursor()

    query = """
    SELECT id, date, heure, titre, type, lieu
    FROM evenements
    WHERE date >= %s AND date <= %s
    """
    
    params = [str(start), str(end)]

    # filtre type
    if filtre == "repet":
        query += " AND type = %s"
        params.append("repet")

    elif filtre == "concert":
        query += " AND type = %s"
        params.append("concert")

    query += " ORDER BY date, heure"

    cursor.execute(query, params)
    events = cursor.fetchall()

    # Réponses de tous les événements du mois, en une seule requête
    # (avant : deux connexions à la base pour chaque événement).
    status_by_event = {}
    stats_by_event = {}
    setlist_by_event = {}
    for event in events:
        status_by_event[event["id"]] = {}
        stats_by_event[event["id"]] = {"present": 0, "absent": 0, "pending": 0}
        setlist_by_event[event["id"]] = get_setlist_filename(event["date"])

    if events:
        cursor.execute("""
            SELECT evenement_id, membre_id, statut
            FROM presences
            WHERE evenement_id = ANY(%s)
        """, ([event["id"] for event in events],))

        for row in cursor.fetchall():
            event_id = row["evenement_id"]
            status_by_event[event_id][row["membre_id"]] = row["statut"]
            if row["statut"] in stats_by_event[event_id]:
                stats_by_event[event_id][row["statut"]] += 1

    cursor.execute("SELECT id, nom, status FROM membres")
    membres = cursor.fetchall()

    next_event = None
    next_month_link = None 
    next_month_label = None
    cursor.execute("""
        SELECT date
        FROM evenements
        WHERE date > %s
        ORDER BY date ASC
        LIMIT 1
    """, (str(end),))
    
    next_event = cursor.fetchone()
    if next_event:
        d = datetime.strptime(next_event["date"], "%Y-%m-%d")
        next_month_label = f"{months_fr[d.month]} {d.year}"
        next_month_link = f"{d.year}-{d.month}"
    conn.close()
    
    return render_template(
        "index.html",
        events=events,
        membres=membres,
        status_by_event=status_by_event,
        stats_by_event=stats_by_event,
        setlist_by_event=setlist_by_event,
        filtre=filtre,
        year=year,
        month=month,
        months_fr=months_fr,
        days_fr=days_fr,
        mois=f"{year:04d}-{month:02d}",
        next_month_link=next_month_link,
        next_month_label=next_month_label
    )

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=10000)
