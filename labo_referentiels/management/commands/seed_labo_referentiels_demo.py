"""Données de DÉMONSTRATION du lot A1 (référentiels du laboratoire). Refuse de s'exécuter si DEBUG=False (sauf --force en recette).

Toutes les méthodes, normes et limites créées ici sont fictives et marquées « démonstration » : les vraies valeurs sont saisies puis validées par les responsables scientifiques.
"""
import io
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from clients.models import ClientProfile
from labo_referentiels import services
from labo_referentiels.models import LimiteApplicable, Matrice, MethodeAnalyse, ModeleFiche, Norme, ParametreAnalytique, UniteMesure
from laboratoires.models import Laboratoire

MOT_DE_PASSE = "Lanema2024!"
COMPTES = [("redacteur.labo.demo", "Aminata", "Soro", "GESTIONNAIRE"), ("responsable.labo.demo", "Yacouba", "Traoré", "GESTIONNAIRE"), ("technicien.labo.demo", "Kouadio", "Brou", "TECHNICIEN")]


def _classeur(titre, lignes, formules):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = titre
    for l in lignes:
        ws.append(l)
    for cellule, f in formules.items():
        ws[cellule] = f
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class Command(BaseCommand):
    help = "Données de démonstration des référentiels du laboratoire (lot A1) - jamais en production."

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true")

    def handle(self, *args, **o):
        if not settings.DEBUG and not o["force"]:
            raise CommandError("Refus : DEBUG=False (production ?).")
        call_command("setup_labo_referentiels", verbosity=0)
        users = {}
        for username, prenom, nom, role in COMPTES:
            u, cree = User.objects.get_or_create(username=username, defaults={"email": f"{username}@lanema.ci", "first_name": prenom, "last_name": nom})
            if cree:
                u.set_password(MOT_DE_PASSE)
                u.save()
            ClientProfile.objects.get_or_create(user=u, defaults={"role": role})
            users[username] = u
        redac, resp = users["redacteur.labo.demo"], users["responsable.labo.demo"]
        if MethodeAnalyse.objects.filter(code="M-PH-01").exists():
            self.stdout.write("Démonstration déjà en place.")
            return
        labo_eau = Laboratoire.objects.filter(code="LEE").first()
        labo_micro = Laboratoire.objects.filter(code="LMP").first()
        labo_alim = Laboratoire.objects.filter(code="LAI").first()
        P = lambda c: ParametreAnalytique.objects.get(code=c)  # noqa: E731
        U = lambda s: UniteMesure.objects.get(symbole=s)  # noqa: E731
        jour = timezone.localdate()

        n1 = Norme.objects.create(reference="NORME-DEMO-01", intitule="Norme de démonstration : détermination du pH des eaux (fictive)", organisme="Démonstration", portee="NATIONALE", annee=2020)
        n2 = Norme.objects.create(reference="NORME-DEMO-02", intitule="Norme de démonstration : dénombrement microbiologique (fictive)", organisme="Démonstration", portee="INTERNATIONALE", annee=2018)
        n0 = Norme.objects.create(reference="NORME-DEMO-00", intitule="Ancienne norme de démonstration (fictive)", organisme="Démonstration", portee="NATIONALE", annee=2005, statut="REMPLACEE", remplacee_par=n1)

        def methode(code, intitule, domaine, labos, accreditee, principe, parametres, etapes, normes):
            m, v = services.creer_methode(redac, {"code": code, "intitule": intitule, "domaine_id": domaine, "accreditee": accreditee, "familles": [], "laboratoires": [l for l in labos if l]},
                                          {"principe": principe, "domaine_application": "Démonstration", "precautions": "Port des équipements de protection individuelle."})
            v.normes.set(normes)
            for i, (lib, detail, duree, critique) in enumerate(etapes, 1):
                v.etapes.create(ordre=i, libelle=lib, detail=detail, duree_minutes=duree, point_critique=critique)
            for i, (code_p, unite) in enumerate(parametres, 1):
                v.parametres.create(parametre=P(code_p), unite=U(unite) if unite else None, ordre=i)
            return m, v

        chim, micro = P("PH").domaine_id, P("E_COLI").domaine_id
        m1, v1 = methode("M-PH-01", "Détermination du pH des eaux (démonstration)", chim, [labo_eau], True, "Mesure potentiométrique à l'aide d'une électrode.",
                         [("PH", "unité pH"), ("TEMPERATURE", "°C")], [("Étalonner le pH-mètre avec les solutions tampons", "Vérifier la pente de l'électrode.", 15, True), ("Rincer l'électrode", "", 2, False),
                                                                       ("Mesurer l'échantillon sous agitation douce", "Attendre la stabilisation de l'affichage.", 5, False), ("Consigner la mesure et la température", "", 3, False)], [n1])
        services.soumettre_version(v1, redac)
        services.valider_version(v1, resp, jour - timedelta(days=200))
        v2 = services.nouvelle_version(m1, redac, "Ajout de la compensation en température")
        v2.etapes.filter(ordre=2).update(detail="Rincer à l'eau déminéralisée entre deux mesures.")
        m2, vm2 = methode("M-MICRO-01", "Dénombrement des coliformes (démonstration)", micro, [labo_micro], False, "Dénombrement sur milieu gélosé après incubation.",
                          [("COLIFORMES_TOTAUX", "UFC/100 mL"), ("E_COLI", "UFC/100 mL")], [("Préparer les dilutions", "", 20, False), ("Filtrer et incuber", "Incubation selon le protocole du laboratoire.", 30, True), ("Dénombrer les colonies", "", 15, False)], [n2])
        services.soumettre_version(vm2, redac)
        m3, vm3 = methode("M-HUM-01", "Détermination de l'humidité des céréales (démonstration)", chim, [labo_alim], False, "Perte de masse à l'étuve.", [("HUMIDITE", "%")], [("Peser la prise d'essai", "", 10, True)], [])

        # Limites (valeurs fictives, à remplacer par celles de la norme ou du texte applicable)
        eaux = Matrice.objects.get(code="EAUX_PROPRES")
        l1 = LimiteApplicable.objects.create(parametre=P("PH"), matrice=eaux, norme=n1, type_limite="PLAGE", valeur_min=6.5, valeur_max=8.5, unite=U("unité pH"), date_effet=jour - timedelta(days=180),
                                             reference_texte="Valeurs de démonstration", saisi_par=redac)
        services.valider_limite(l1, resp)
        LimiteApplicable.objects.create(parametre=P("TURBIDITE"), matrice=eaux, reference_texte="Valeur de démonstration à remplacer par le texte applicable", type_limite="MAX", valeur_max=5, unite=U("NTU"),
                                        date_effet=jour, saisi_par=redac)
        l3 = LimiteApplicable.objects.create(parametre=P("SALMONELLES"), norme=n2, type_limite="ABSENCE", mention="Absence dans 25 g", date_effet=jour - timedelta(days=90), saisi_par=redac)
        services.valider_limite(l3, resp)

        # Modèles de fiches et import d'anciens fichiers
        pesee = _classeur("Pesée", [["Échantillon", "Masse (g)"], ["Éch. 1", 10.02], ["Éch. 2", 10.05], ["Moyenne", None]], {"B4": "=AVERAGE(B2:B3)"})
        ph = _classeur("pH", [["Mesure", "Valeur"], ["Mesure 1", 12.4], ["Mesure 2", 12.6], ["Mesure 3", 12.5], ["Moyenne", None], ["Écart-type", None]], {"B5": "=AVERAGE(B2:B4)", "B6": "=ROUND(STDEV(B2:B4),2)"})
        for code, titre, cat, contenu, nom in (("FICHE-PESEE", "Fiche de pesée", "PESEE", pesee, "fiche_pesee.xlsx"), ("FICHE-PH", "Fiche de détermination du pH", "PH", ph, "fiche_ph.xlsx")):
            mod = ModeleFiche.objects.create(code=code, titre=titre, type_document="EXCEL", categorie=cat, laboratoire=labo_eau, cree_par=redac, methode=m1 if code == "FICHE-PH" else None)
            vm = services.deposer_version_modele(mod, SimpleUploadedFile(nom, contenu), redac, "Modèle repris des fichiers des techniciens (démonstration)")
            if code == "FICHE-PH":
                services.valider_version_modele(vm, resp)
        services.importer(SimpleUploadedFile("dosage_acidite_ancien.xlsx", _classeur("Dosage", [["Prise d'essai (g)", 5.0], ["Volume titrant (mL)", 12.3], ["Acidité (%)", None]], {"B3": "=B2*0.1/B1*100"})), redac,
                          "Ancien fichier d'un technicien (démonstration)")
        self.stdout.write("Démonstration du laboratoire (lot A1) créée. Comptes (mot de passe Lanema2024!) : redacteur.labo.demo, responsable.labo.demo, technicien.labo.demo. Page : /app/referentiels")
