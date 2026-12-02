"""Plan comptable SYSCOHADA révisé - liste de base (comptes à 2 chiffres des
classes 1 à 8 et quelques comptes courants à 3 chiffres).

Liste volontairement non exhaustive : elle est à compléter et à valider par
l'Agent comptable avant utilisation en comptabilité (Lot 6). Types : ACTIF,
PASSIF, CHARGE, PRODUIT (les comptes de tiers sont classés selon leur sens
habituel)."""

COMPTES = [
    # Classe 1 - Ressources durables
    ("10", "Capital", "PASSIF"), ("11", "Réserves", "PASSIF"), ("12", "Report à nouveau", "PASSIF"),
    ("13", "Résultat net de l'exercice", "PASSIF"), ("14", "Subventions d'investissement", "PASSIF"),
    ("15", "Provisions réglementées et fonds assimilés", "PASSIF"), ("16", "Emprunts et dettes assimilées", "PASSIF"),
    ("17", "Dettes de crédit-bail et contrats assimilés", "PASSIF"),
    ("18", "Dettes liées à des participations et comptes de liaison", "PASSIF"),
    ("19", "Provisions financières pour risques et charges", "PASSIF"),
    # Classe 2 - Actif immobilisé
    ("21", "Immobilisations incorporelles", "ACTIF"), ("22", "Terrains", "ACTIF"),
    ("23", "Bâtiments, installations techniques et agencements", "ACTIF"),
    ("24", "Matériel, mobilier et actifs biologiques", "ACTIF"),
    ("25", "Avances et acomptes versés sur immobilisations", "ACTIF"), ("26", "Titres de participation", "ACTIF"),
    ("27", "Autres immobilisations financières", "ACTIF"), ("28", "Amortissements", "ACTIF"),
    ("29", "Dépréciations des immobilisations", "ACTIF"),
    # Classe 3 - Stocks
    ("31", "Marchandises", "ACTIF"), ("32", "Matières premières et fournitures liées", "ACTIF"),
    ("33", "Autres approvisionnements", "ACTIF"), ("34", "Produits en cours", "ACTIF"), ("35", "Services en cours", "ACTIF"),
    ("36", "Produits finis", "ACTIF"), ("37", "Produits intermédiaires et résiduels", "ACTIF"),
    ("38", "Stocks en cours de route, en consignation ou en dépôt", "ACTIF"), ("39", "Dépréciations des stocks", "ACTIF"),
    # Classe 4 - Tiers
    ("40", "Fournisseurs et comptes rattachés", "PASSIF"), ("401", "Fournisseurs, dettes en compte", "PASSIF"),
    ("41", "Clients et comptes rattachés", "ACTIF"), ("411", "Clients", "ACTIF"),
    ("42", "Personnel", "PASSIF"), ("43", "Organismes sociaux", "PASSIF"), ("44", "État et collectivités publiques", "PASSIF"),
    ("443", "État, TVA facturée", "PASSIF"), ("445", "État, TVA récupérable", "ACTIF"),
    ("45", "Organismes internationaux", "PASSIF"), ("46", "Associés et groupe", "PASSIF"),
    ("47", "Débiteurs et créditeurs divers", "ACTIF"), ("48", "Créances et dettes hors activités ordinaires", "ACTIF"),
    ("49", "Dépréciations et risques provisionnés (tiers)", "ACTIF"),
    # Classe 5 - Trésorerie
    ("50", "Titres de placement", "ACTIF"), ("51", "Valeurs à encaisser", "ACTIF"), ("52", "Banques", "ACTIF"),
    ("521", "Banques locales", "ACTIF"), ("53", "Établissements financiers et assimilés", "ACTIF"),
    ("54", "Instruments de trésorerie", "ACTIF"), ("56", "Banques, crédits de trésorerie et d'escompte", "PASSIF"),
    ("57", "Caisse", "ACTIF"), ("571", "Caisse siège", "ACTIF"),
    ("58", "Régies d'avances, accréditifs et virements internes", "ACTIF"),
    ("59", "Dépréciations et risques provisionnés (trésorerie)", "ACTIF"),
    # Classe 6 - Charges des activités ordinaires
    ("60", "Achats et variations de stocks", "CHARGE"), ("605", "Autres achats", "CHARGE"), ("61", "Transports", "CHARGE"), ("62", "Services extérieurs A", "CHARGE"),
    ("63", "Services extérieurs B", "CHARGE"), ("631", "Frais bancaires", "CHARGE"), ("64", "Impôts et taxes", "CHARGE"), ("65", "Autres charges", "CHARGE"),
    ("66", "Charges de personnel", "CHARGE"), ("661", "Rémunérations directes versées au personnel national", "CHARGE"),
    ("67", "Frais financiers et charges assimilées", "CHARGE"), ("68", "Dotations aux amortissements", "CHARGE"),
    ("69", "Dotations aux provisions et dépréciations", "CHARGE"),
    # Classe 7 - Produits des activités ordinaires
    ("70", "Ventes", "PRODUIT"), ("706", "Services vendus", "PRODUIT"), ("71", "Subventions d'exploitation", "PRODUIT"),
    ("72", "Production immobilisée", "PRODUIT"), ("73", "Variations de stocks de biens et de services produits", "PRODUIT"),
    ("75", "Autres produits", "PRODUIT"), ("77", "Revenus financiers et assimilés", "PRODUIT"), ("78", "Transferts de charges", "PRODUIT"),
    ("79", "Reprises de provisions, dépréciations et autres", "PRODUIT"),
    # Classe 8 - Autres charges et autres produits (hors activités ordinaires)
    ("81", "Valeurs comptables des cessions d'immobilisations", "CHARGE"), ("82", "Produits des cessions d'immobilisations", "PRODUIT"),
    ("83", "Charges hors activités ordinaires", "CHARGE"), ("84", "Produits hors activités ordinaires", "PRODUIT"),
    ("85", "Dotations hors activités ordinaires", "CHARGE"), ("86", "Reprises hors activités ordinaires", "PRODUIT"),
    ("87", "Participation des travailleurs", "CHARGE"), ("88", "Subventions d'équilibre", "PRODUIT"),
    ("89", "Impôts sur le résultat", "CHARGE"),
]

JOURNAUX = [
    ("AC", "Journal des achats"),
    ("VE", "Journal des ventes et recettes"),
    ("BQ", "Journal de banque"),
    ("CA", "Journal de caisse"),
    ("OD", "Journal des opérations diverses"),
    ("AN", "Journal des à-nouveaux"),
]
