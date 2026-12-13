"""Données de DÉMONSTRATION du circuit des résultats (registre, complément, validation, page de garde, envoi). Refuse de s'exécuter si DEBUG=False (sauf --force en recette).

Deux dossiers clients fictifs : l'un attend la validation du sous-directeur, l'autre est validé, sa page de garde éditée et signée, prêt à être envoyé."""
import io

from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from clients.models import ClientProfile
from labo_circuit import services as circuit_labo
from labo_circuit.models import ValidationResultats
from labo_fiches import services as fiches
from labo_fiches import traitement as trt
from labo_fiches.models import GabaritFiche
from labo_qualite import controle
from labo_qualite.models import CritereControle
from labo_reception import services as reception
from labo_reception.models import ReceptionEchantillon
from labo_referentiels.models import Matrice, MethodeAnalyse
from laboratoires.models import Laboratoire
from qualite import circuit
from qualite.models import Echantillon

MOT_DE_PASSE = "Lanema2024!"


def _signature(texte, couleur=(25, 45, 120)):
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (360, 120), (255, 255, 255, 0))
    d = ImageDraw.Draw(img)
    d.line([(15, 85), (70, 30), (110, 90), (160, 35), (215, 88), (270, 40), (340, 70)], fill=couleur, width=5)
    d.text((18, 96), texte, fill=couleur)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return ContentFile(buf.getvalue(), name=f"signature_{texte.split()[0].lower()}.png")


class Command(BaseCommand):
    help = "Données de démonstration du circuit des résultats du laboratoire - jamais en production."

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true")

    def handle(self, *args, **o):
        if not settings.DEBUG and not o["force"]:
            raise CommandError("Refus : DEBUG=False (production ?).")
        call_command("seed_labo_qualite_demo", verbosity=0)
        with transaction.atomic():
            self._creer()

    def _creer(self):
        if User.objects.filter(username="sousdirecteur.labo.demo").exists():
            self.stdout.write("Démonstration déjà en place.")
            return
        comptes = {}
        for username, prenom, nom, role in (("sousdirecteur.labo.demo", "Mariam", "Coulibaly", "SOUS_DIRECTEUR"), ("secretaire.labo.demo", "Ruth", "Aka", "SECRETAIRE"),
                                            ("client.circuit.demo", "Serge", "Kouamé", "CLIENT")):
            u, cree = User.objects.get_or_create(username=username, defaults={"email": f"{username}@lanema.ci", "first_name": prenom, "last_name": nom})
            if cree:
                u.set_password(MOT_DE_PASSE)
                u.save()
            ClientProfile.objects.get_or_create(user=u, defaults={"role": role})
            comptes[username] = u
        client = comptes["client.circuit.demo"]
        p = client.client_profile
        p.raison_sociale, p.telephone = "Société des Eaux (démonstration)", "0707000000"
        p.save()
        tech, resp, sd = User.objects.get(username="technicien.labo.demo"), User.objects.get(username="responsable.labo.demo"), comptes["sousdirecteur.labo.demo"]
        rec = User.objects.get(username="reception.labo.demo")
        for u in (tech, resp, sd):
            prof = u.client_profile
            if not prof.signature_image:
                prof.signature_image.save(f"sig_{u.username}.png", _signature(u.get_full_name() or u.username), save=True)
        eau = Laboratoire.objects.get(code="LEE")
        m_ph = MethodeAnalyse.objects.get(code="M-PH-01")
        g_ph, g_cond = GabaritFiche.objects.get(code="FT-PH-DEMO"), GabaritFiche.objects.get(code="FT-COND-DEMO")
        temoin = CritereControle.objects.filter(code="CQ-PH-TEMOIN-DEMO").first()
        if temoin:  # contrôle obligatoire de la série du jour
            controle.enregistrer_controle(tech, temoin, {"valeurs": ["7.02"]})

        def dossier(n, designation, lectures, conductivite):
            from demandes.models import DemandeDevis
            from facturation.models import DemandeAnalyse, Proforma

            devis = DemandeDevis.objects.create(numero=f"DV-DEMO-CIRC-{n}", client=client, type_analyse="Analyses physico-chimiques des eaux")
            pro = Proforma.objects.create(numero=f"PF-DEMO-CIRC-{n}", client=client, demande_devis=devis, statut="ACCEPTEE")
            da = DemandeAnalyse.objects.create(numero=f"DA-DEMO-CIRC-{n}", client=client, demande_devis=devis, proforma=pro)
            e = Echantillon.objects.create(designation=designation, type_echantillon="Eau", date_reception=timezone.localdate(), demande=da, lieu_prelevement="Abidjan (démonstration)",
                                           prelevement_par="Client", numero_lot=f"LOT-{n}")
            ReceptionEchantillon.objects.create(echantillon=e, matrice=Matrice.objects.get(code="EAUX_PROPRES"), receptionnaire=rec)
            f = circuit.creer_fiche(da, {"echantillons": [{"id": e.pk, "laboratoires": [eau.pk], "parametres": "pH, conductivité"}], "delai_realisation": "5 jours ouvrés"}, rec)
            circuit.transmettre_au_laboratoire(f, rec)
            circuit.receptionner_labo(f, eau.pk, "CONFORME", "", tech)
            a = reception.ajouter_analyse(e, resp, {"methode": m_ph, "service": eau})
            reception.programmer(a, resp, tech, eau, timezone.localdate(), delai_jours_ouvres=5)
            reception.demarrer(a, tech)
            f1 = fiches.creer_fiche(tech, g_ph, a)
            fiches.enregistrer(f1, tech, {"date_mesure": str(timezone.localdate()), "temperature": "22", "aspect": "Limpide", "lectures": [{"ph": x} for x in lectures]})
            fiches.soumettre(f1, tech, terminer_analyse=True)
            f2 = trt.ajouter_parametre(f1.traitement, tech, g_cond)
            fiches.enregistrer(f2, tech, {"temperature": "24", "lecture": conductivite})
            fiches.soumettre(f2, tech)
            trt.verifier_transcription(f1.traitement, tech, True)
            return f, ValidationResultats.objects.get(suivi__fiche=f)

        f1, v1 = dossier(1, "Eau de forage - Bingerville (démonstration)", ["7.10", "7.14", "7.12"], "455")
        d = circuit_labo.demander_complement(tech, f1, {"type_demande": "COMPLEMENT", "objet": "Heure de prélèvement", "message": "L'heure de prélèvement ne figure pas sur la FET.", "service": eau.pk})
        circuit_labo.repondre_complement(d, rec, "Prélèvement effectué à 08h30 selon le client.")
        circuit_labo.cloturer_complement(d, tech)
        circuit_labo.soumettre(v1, tech)
        circuit_labo.verifier(v1, resp, "Résultats cohérents")

        f2, v2 = dossier(2, "Eau de consommation - Cocody (démonstration)", ["8.62", "8.66", "8.64"], "820")
        circuit_labo.soumettre(v2, tech)
        circuit_labo.verifier(v2, resp)
        circuit_labo.valider(v2, sd, "RECEPTION", "Bon pour édition")
        f2.refresh_from_db()
        circuit.recevoir_resultats(f2, rec)
        rap = f2.rapports.get()
        rap.directeur_nom = "Directeur de la DEA (démonstration)"
        rap.save()
        circuit.editer_rapport(rap, rec)
        rap.statut, rap.date_signature = "SIGNE", timezone.localdate()
        rap.save(update_fields=["statut", "date_signature", "updated_at"])
        self.stdout.write(f"Démonstration créée : /app/circuit. FET {f1.numero} à valider par le sous-directeur ; rapport {rap.reference} signé, à envoyer. "
                          "Comptes (mot de passe Lanema2024!) : sousdirecteur.labo.demo, secretaire.labo.demo, client.circuit.demo")
