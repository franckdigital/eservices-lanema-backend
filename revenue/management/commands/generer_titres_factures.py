"""Rattrape les factures du laboratoire réglées ou engagées qui n'ont pas encore de titre de recette. Idempotent.

Usage : python manage.py generer_titres_factures"""
from django.core.management.base import BaseCommand

from revenue import services


class Command(BaseCommand):
    help = "Crée un titre de recette pour chaque facture du laboratoire réglée ou engagée (prise en charge automatique)."

    def handle(self, *args, **options):
        crees = services.generer_titres_factures()
        self.stdout.write(self.style.SUCCESS(f"{len(crees)} titre(s) créé(s)."))
