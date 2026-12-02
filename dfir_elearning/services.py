"""Lot 8 DFIR - Ressources pédagogiques et LMS : bibliothèque versionnée (seule la version validée est servie aux apprenants),
cours en modules et leçons, quiz notés automatiquement, progression et résultats, classes virtuelles (invitations), forum par cours.
Hypothèse à cadrer : hébergement des vidéos (fichier sur le serveur ou lien vers une plateforme externe : les deux sont possibles)."""
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .models import ClasseVirtuelle, FilForum, Lecon, MessageForum, ProgressionLecon, Quiz, RessourcePedagogique, TentativeQuiz, VersionRessource


# ---------------------------------------------------------------- Bibliothèque
def nouvelle_version(r, user, fichier=None, url="", commentaire=""):
    if not fichier and not url:
        raise ValidationError({"detail": "Joindre un fichier ou indiquer un lien."})
    if r.versions.filter(statut__in=("BROUILLON", "A_VALIDER")).exists():
        raise ValidationError({"detail": "Une version est déjà en préparation pour cette ressource."})
    n = (r.versions.aggregate(m=Max("numero"))["m"] or 0) + 1
    return VersionRessource.objects.create(ressource=r, numero=n, fichier=fichier, url=url or "", commentaire=commentaire[:255], depose_par=user)


def soumettre_version(v):
    if v.statut not in ("BROUILLON", "REJETEE"):
        raise ValidationError({"detail": "Version déjà soumise ou validée."})
    v.statut, v.motif = "A_VALIDER", ""
    v.save(update_fields=["statut", "motif"])
    return v


@transaction.atomic
def decider_version(v, user, valider, motif=""):
    if v.statut != "A_VALIDER":
        raise ValidationError({"detail": "Version non soumise."})
    if v.depose_par_id == user.pk:
        raise ValidationError({"detail": "La version est validée par une autre personne que celle qui l'a déposée."})
    if not valider:
        if not motif.strip():
            raise ValidationError({"motif": "Motif obligatoire."})
        v.statut, v.motif = "REJETEE", motif[:255]
        v.save(update_fields=["statut", "motif"])
        return v
    VersionRessource.objects.filter(ressource=v.ressource, statut="VALIDEE").update(statut="REMPLACEE")
    v.statut, v.valide_par, v.valide_le = "VALIDEE", user, timezone.now()
    v.save(update_fields=["statut", "valide_par", "valide_le"])
    return v


def lien_ressource(r, compter=False):
    v = r.version_en_vigueur() if r else None
    if v is None:
        return None
    if compter:
        VersionRessource.objects.filter(pk=v.pk).update(telechargements=v.telechargements + 1)
    return v.url or (v.fichier.url if v.fichier else None)


# ---------------------------------------------------------------- Accès des apprenants
def formations_du_participant(participant):
    from dfir_formations.models import InscriptionParticipant

    return set(InscriptionParticipant.objects.filter(participant=participant, abandon=False, statut="INSCRIT").values_list("session__formation_id", flat=True))


def acces(participant, formation_id):
    return formation_id in formations_du_participant(participant)


# ---------------------------------------------------------------- Quiz
def verifier_quiz(quiz):
    questions = list(quiz.questions.prefetch_related("choix"))
    if not questions:
        raise ValidationError({"detail": "Le quiz ne contient aucune question."})
    for q in questions:
        bons = [c for c in q.choix.all() if c.correct]
        if len(q.choix.all()) < 2:
            raise ValidationError({"detail": f"Question « {q.enonce[:40]} » : au moins deux choix."})
        if not bons:
            raise ValidationError({"detail": f"Question « {q.enonce[:40]} » : aucune bonne réponse."})
        if q.type_question in ("UNIQUE", "VRAI_FAUX") and len(bons) != 1:
            raise ValidationError({"detail": f"Question « {q.enonce[:40]} » : une seule bonne réponse attendue."})


def publier_quiz(quiz):
    verifier_quiz(quiz)
    quiz.publie = True
    quiz.save(update_fields=["publie"])
    return quiz


def tentatives_restantes(quiz, participant):
    if quiz.tentatives_max is None:
        return None
    return max(0, quiz.tentatives_max - quiz.tentatives.filter(participant=participant).count())


@transaction.atomic
def corriger(quiz, participant, reponses):
    """reponses : {question_id: [choix_id, ...]} ; une question est juste si les choix cochés sont exactement les bonnes réponses."""
    if not quiz.publie:
        raise ValidationError({"detail": "Quiz non publié."})
    if not acces(participant, quiz.formation_id):
        raise ValidationError({"detail": "Vous n'êtes pas inscrit à cette formation."})
    reste = tentatives_restantes(quiz, participant)
    if reste == 0:
        raise ValidationError({"detail": "Nombre maximal de tentatives atteint."})
    points, total, detail = Decimal(0), Decimal(0), []
    rep = {str(k): {int(x) for x in (v if isinstance(v, list) else [v])} for k, v in (reponses or {}).items()}
    for q in quiz.questions.prefetch_related("choix"):
        bons = {c.pk for c in q.choix.all() if c.correct}
        coches = rep.get(str(q.pk), set())
        ok = coches == bons
        total += q.points
        if ok:
            points += q.points
        detail.append({"question": q.pk, "correct": ok, "bonnes_reponses": sorted(bons), "explication": q.explication})
    score = (points / total * 100).quantize(Decimal("0.1")) if total else Decimal(0)
    reussi = None if quiz.seuil_reussite is None else score >= quiz.seuil_reussite
    t = TentativeQuiz.objects.create(quiz=quiz, participant=participant, reponses={k: sorted(v) for k, v in rep.items()}, points=points, points_max=total, score=score, reussi=reussi)
    return t, detail


# ---------------------------------------------------------------- Progression
def progression(participant, formation):
    lecons = list(Lecon.objects.filter(formation=formation, publiee=True).values_list("pk", flat=True))
    vues = ProgressionLecon.objects.filter(participant=participant, lecon_id__in=lecons, vu=True).count()
    quiz = list(Quiz.objects.filter(formation=formation, publie=True))
    valides = 0
    meilleurs = {}
    for q in quiz:
        ts = list(q.tentatives.filter(participant=participant))
        if ts:
            meilleurs[q.pk] = max(float(t.score) for t in ts)
            if q.seuil_reussite is None or any(t.reussi for t in ts):
                valides += 1
    total = len(lecons) + len(quiz)
    return {"lecons_vues": vues, "lecons": len(lecons), "quiz_valides": valides, "quiz": len(quiz), "meilleurs_scores": meilleurs,
            "pourcentage": round((vues + valides) / total * 100, 1) if total else None}


def suivi_apprenants(formation):
    from dfir_formations.models import InscriptionParticipant

    res = []
    vus = set()
    for ins in InscriptionParticipant.objects.filter(session__formation=formation, statut="INSCRIT", abandon=False).select_related("participant__entreprise", "session"):
        p = ins.participant
        if p.pk in vus:
            continue
        vus.add(p.pk)
        pr = progression(p, formation)
        cert = getattr(ins, "certificat", None)
        res.append({"participant": p.pk, "nom": str(p), "entreprise": p.entreprise.nom if p.entreprise_id else None, "session": ins.session.code, "compte": bool(p.user_id),
                    **pr, "document": {"numero": cert.numero, "type": cert.get_type_document_display()} if cert and not cert.annule else None})
    return sorted(res, key=lambda r: -(r["pourcentage"] or 0))


# ---------------------------------------------------------------- Classes virtuelles
def inviter(classe):
    ins = classe.session.inscriptions.filter(statut="INSCRIT").select_related("participant")
    dest = [i.participant.email for i in ins if i.participant.email]
    debut = timezone.localtime(classe.date_debut)
    for e in dest:
        send_mail(subject=f"Classe virtuelle : {classe.titre}",
                  message=(f"Bonjour,\n\nVous êtes invité(e) à la classe virtuelle « {classe.titre} » ({classe.session.formation.titre}) le {debut:%d/%m/%Y à %H:%M}.\n"
                           f"Lien de connexion : {classe.join_url}\n\nLa DFIR - LANEMA"),
                  from_email=getattr(settings, "DEFAULT_FROM_EMAIL", None), recipient_list=[e], fail_silently=True)
    classe.invitations_le = timezone.now()
    classe.save(update_fields=["invitations_le"])
    return {"envoyes": len(dest), "sans_email": ins.count() - len(dest)}


# ---------------------------------------------------------------- Forum
def nom_auteur(u):
    if u is None:
        return "Compte supprimé"
    p = getattr(u, "participant_dfir_profile", None)
    return str(p) if p else (u.get_full_name() or u.username)


def poster(fil, user, contenu):
    if fil.ferme:
        raise ValidationError({"detail": "Discussion fermée."})
    if not (contenu or "").strip():
        raise ValidationError({"contenu": "Message vide."})
    m = MessageForum.objects.create(fil=fil, auteur=user, contenu=contenu.strip()[:5000])
    FilForum.objects.filter(pk=fil.pk).update(dernier_message_le=timezone.now())
    return m


def accepter_reponse(m, user, est_moderateur):
    fil = m.fil
    if fil.type_fil != "QUESTION":
        raise ValidationError({"detail": "Seule une question a une réponse acceptée."})
    if not (est_moderateur or fil.auteur_id == user.pk):
        raise ValidationError({"detail": "Réservé à l'auteur de la question et aux modérateurs."})
    if fil.messages.order_by("created_at", "id").first() == m:
        raise ValidationError({"detail": "Le premier message est la question elle-même."})
    MessageForum.objects.filter(fil=fil).update(reponse_acceptee=False)
    m.reponse_acceptee = True
    m.save(update_fields=["reponse_acceptee"])
    fil.resolu = True
    fil.save(update_fields=["resolu"])
    return m


# ---------------------------------------------------------------- Tableau de bord
def tableau_de_bord():
    from dfir_formations.models import Formation

    versions = VersionRessource.objects.all()
    return {
        "ressources": RessourcePedagogique.objects.filter(archivee=False).count(),
        "ressources_en_vigueur": RessourcePedagogique.objects.filter(archivee=False, versions__statut="VALIDEE").distinct().count(),
        "versions_a_valider": versions.filter(statut="A_VALIDER").count(),
        "telechargements": sum(versions.values_list("telechargements", flat=True)),
        "cours_en_ligne": Formation.objects.filter(lecons__publiee=True).distinct().count(),
        "modules": Formation.objects.filter(modules__isnull=False).distinct().count(),
        "quiz_publies": Quiz.objects.filter(publie=True).count(),
        "tentatives_30j": TentativeQuiz.objects.filter(created_at__gte=timezone.now() - timedelta(days=30)).count(),
        "questions_sans_reponse": FilForum.objects.filter(type_fil="QUESTION", resolu=False, ferme=False).count(),
        "classes_a_venir": ClasseVirtuelle.objects.filter(date_debut__gte=timezone.now()).count(),
    }
