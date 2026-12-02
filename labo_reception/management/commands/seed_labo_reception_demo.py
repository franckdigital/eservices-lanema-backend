"""Données de DÉMONSTRATION des lots A2 et A3 (réception des échantillons, programmation des analyses). Refuse de s'exécuter si DEBUG=False (sauf --force en recette)."""
import io
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from clients.models import ClientProfile
from labo_referentiels.models import Matrice, MethodeAnalyse, ParametreAnalytique
from labo_reception import services
from laboratoires.models import Laboratoire
from qualite.models import Echantillon

MOT_DE_PASSE = "Lanema2024!"


def _photo(couleur):
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (640, 420), couleur)
    ImageDraw.Draw(img).ellipse((220, 90, 420, 330), fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, "JPEG")
    return SimpleUploadedFile("photo_flacon.jpg", buf.getvalue(), content_type="image/jpeg")


class Command(BaseCommand):
    help = "Données de démonstration de la réception et de la programmation (lots A2 et A3) - jamais en production."

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true")

    def handle(self, *args, **o):
        if not settings.DEBUG and not o["force"]:
            raise CommandError("Refus : DEBUG=False (production ?).")
        call_command("seed_labo_referentiels_demo", verbosity=0)
        if Echantillon.objects.filter(designation="Eau de forage (démonstration)").exists():
            self.stdout.write("Démonstration déjà en place.")
            return
        users = {}
        for username, prenom, nom, role in (("reception.labo.demo", "Fatou", "Koné", "RECEPTION"), ("technicien2.labo.demo", "Ismaël", "Ouattara", "TECHNICIEN")):
            u, cree = User.objects.get_or_create(username=username, defaults={"email": f"{username}@lanema.ci", "first_name": prenom, "last_name": nom})
            if cree:
                u.set_password(MOT_DE_PASSE)
                u.save()
            ClientProfile.objects.get_or_create(user=u, defaults={"role": role})
            users[username] = u
        rec, resp = users["reception.labo.demo"], User.objects.get(username="responsable.labo.demo")
        t1, t2 = User.objects.get(username="technicien.labo.demo"), users["technicien2.labo.demo"]
        eau, micro, alim = (Laboratoire.objects.filter(code=c).first() for c in ("LEE", "LMP", "LAI"))
        P = lambda c: ParametreAnalytique.objects.get(code=c)  # noqa: E731
        m_ph = MethodeAnalyse.objects.get(code="M-PH-01")
        jour = timezone.localdate()
        base = {"quantite_suffisante": True, "conditionnement_conforme": True, "etat_conforme": True, "delai_conforme": True}

        # 1. Eau de forage : acceptée, stockée, transférée ; trois analyses à des stades différents
        e1 = services.recevoir(rec, {**base, "designation": "Eau de forage (démonstration)", "type_echantillon": "Eau", "quantite": "2 litres", "provenance": "Forage de San Pedro",
                                     "prelevement_par": "M. Coulibaly (client)", "numero_lot": "F-2026-14", "conditionnement": "Flacon polyéthylène 2 L", "etat": ["LIQUIDE"], "emplacement": "Réfrigérateur 1",
                                     "date_prelevement": jour - timedelta(days=2), "matrice": Matrice.objects.get(code="EAUX_PROPRES")})
        services.ajouter_piece(e1, _photo((70, 130, 180)), "PHOTO", "Flacon à l'arrivée", rec)
        a1 = services.ajouter_analyse(e1, resp, {"methode": m_ph, "service": eau, "priorite": "URGENTE"})
        a2 = services.ajouter_analyse(e1, resp, {"parametre": P("CONDUCTIVITE"), "service": eau})
        a3 = services.ajouter_analyse(e1, resp, {"parametre": P("TURBIDITE"), "service": eau})
        services.programmer(a1, resp, t1, eau, jour, delai_jours_ouvres=3, priorite="URGENTE")
        services.demarrer(a1, t1)
        services.deplacer(e1, rec, "TRANSFERT", "Paillasse E2", eau, "Mise à disposition du technicien")
        services.programmer(a3, resp, t2, eau, jour - timedelta(days=4), date_limite=jour - timedelta(days=1))  # en retard
        self.stdout.write(f"{e1.code_echantillon} : 3 analyses ({a2.libelle} reste à programmer)")

        # 2. Farine de blé : acceptée sous réserve (quantité limite)
        e2 = services.recevoir(rec, {**base, "quantite_suffisante": False, "decision": "SOUS_RESERVE", "observations": "Quantité limite : une seule analyse possible (humidité).", "designation": "Farine de blé (démonstration)",
                                     "type_echantillon": "Céréales et dérivés", "quantite": "100 g", "provenance": "Minoterie d'Abidjan", "etat": ["POUDRE"], "emplacement": "Armoire sèche A"})
        a4 = services.ajouter_analyse(e2, resp, {"parametre": P("HUMIDITE"), "service": alim})
        services.programmer(a4, resp, t2, alim, jour + timedelta(days=1), delai_jours_ouvres=2)
        services.suspendre(a4, resp, "Étuve en maintenance jusqu'à demain")

        # 3. Eau de rivière : refusée à la réception
        e3 = services.recevoir(rec, {**base, "etat_conforme": False, "decision": "REFUSE", "motif_refus": "Flacon cassé à l'arrivée, contenu perdu.", "designation": "Eau de rivière (démonstration)",
                                     "type_echantillon": "Eau", "quantite": "500 mL", "provenance": "Rivière Bandama"})
        services.informer_client(e3, rec)

        # 4. Dénombrement microbiologique avec une analyse complémentaire
        e4 = services.recevoir(rec, {**base, "designation": "Lait pasteurisé (démonstration)", "type_echantillon": "Produit alimentaire", "quantite": "500 mL", "provenance": "Laiterie de Yamoussoukro",
                                     "etat": ["LIQUIDE"], "emplacement": "Réfrigérateur 2"})
        a5 = services.ajouter_analyse(e4, resp, {"parametre": P("COLIFORMES_TOTAUX"), "service": micro})
        services.programmer(a5, resp, t2, micro, jour, delai_jours_ouvres=2)
        services.demarrer(a5, t2)
        services.ajouter_analyse(e4, resp, {"parametre": P("E_COLI"), "service": micro, "priorite": "URGENTE"}, a5, "Présence de coliformes à confirmer par la recherche d'E. coli")

        # 5. Échantillon dont l'analyse est terminée
        e5 = services.recevoir(rec, {**base, "designation": "Eau de consommation (démonstration)", "type_echantillon": "Eau", "quantite": "1 litre", "provenance": "Réseau de distribution, Yopougon", "emplacement": "Réfrigérateur 1"})
        a6 = services.ajouter_analyse(e5, resp, {"methode": m_ph, "service": eau})
        services.programmer(a6, resp, t1, eau, jour - timedelta(days=3), delai_jours_ouvres=2)
        services.demarrer(a6, t1)
        services.terminer(a6, t1)
        self.stdout.write("Démonstration créée : /app/echantillons/registre et /app/programmation. Comptes (mot de passe Lanema2024!) : reception.labo.demo, technicien.labo.demo, technicien2.labo.demo, responsable.labo.demo")
