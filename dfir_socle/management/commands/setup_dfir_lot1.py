from django.core.management.base import BaseCommand

from dfir_socle.services import mettre_en_place


class Command(BaseCommand):
    help = "Met en place le socle DFIR : services, matrice des droits, référentiels et circuits de validation. Relançable sans risque."

    def handle(self, *args, **opts):
        r = mettre_en_place()
        self.stdout.write(f"Direction DFIR {'créée' if r['direction'] else 'existante'} ; {r['services']} service(s), {r['droits']} droit(s), "
                          f"{r['referentiels']} valeur(s) de référentiel et {r['circuits']} circuit(s) ajoutés.")
