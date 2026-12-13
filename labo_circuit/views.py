"""API du circuit des résultats (/api/labo/circuit/) : registre, demandes de complément, validation, rapports à éditer et à envoyer, traçabilité.

Consultation : personnel du laboratoire (essais.view) ou de la réception et du secrétariat (echantillons.view)."""
from io import BytesIO

from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import permissions
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from clients.permissions_catalog import user_has_permission
from facturation.models import CompteEmailLabo
from laboratoires.models import Laboratoire
from qualite.models import FETLaboratoire, FicheExecutionTravaux, RapportEssaiLabo
from workflow.audit import journaliser

from . import envoi, services
from .models import DemandeComplement, EntreeRegistre, ValidationResultats


class Lecture(permissions.BasePermission):
    def has_permission(self, request, view):
        u = request.user
        role = getattr(getattr(u, "client_profile", None), "role", None)
        return bool(u and u.is_authenticated and role not in (None, "CLIENT", "FOURNISSEUR")
                    and (user_has_permission(u, "essais.view") or user_has_permission(u, "echantillons.view")))


def _nom(u):
    return (u.get_full_name() or u.username) if u else None


def _rattraper():
    """FET reçues avant la mise en service du registre : crée leur entrée et leur dossier de validation."""
    for s in FETLaboratoire.objects.filter(statut__in=("RECU", "RESULTATS_TRANSMIS"), registre__isnull=True).select_related("fiche__demande__client", "laboratoire")[:200]:
        services.enregistrer_entree(s, s.receptionne_par)


def entree_json(e, detail=False):
    v = getattr(e.suivi, "validation", None)
    out = {"id": e.pk, "numero": e.numero, "date_entree": e.date_entree, "service": e.service.nom, "service_id": e.service_id, "fet": e.fiche.numero, "fet_id": e.fiche_id,
           "demande": e.demande_numero, "client": e.client_raison_sociale, "code_client": e.code_client, "contact": e.client_contact, "nature": e.nature_objet,
           "delai": e.delai_realisation, "echantillons": e.echantillons, "nb_echantillons": len(e.echantillons), "acceptation": e.acceptation, "reserves": e.reserves,
           "receptionne_par": _nom(e.receptionne_par), "observations": e.observations, "suivi_statut": e.suivi.get_statut_display(),
           "validation": v.pk if v else None, "validation_statut": v.statut if v else None, "validation_libelle": v.get_statut_display() if v else None}
    if detail:
        out["demandes"] = [complement_json(d) for d in e.fiche.demandes_complement.filter(Q(service=e.service) | Q(service__isnull=True))]
    return out


def complement_json(d):
    return {"id": d.pk, "numero": d.numero, "fet": d.fiche.numero, "fet_id": d.fiche_id, "service": d.service.nom if d.service_id else None, "echantillon": d.echantillon.code_echantillon if d.echantillon_id else None,
            "type": d.type_demande, "type_libelle": d.get_type_demande_display(), "objet": d.objet, "message": d.message, "statut": d.statut, "statut_libelle": d.get_statut_display(),
            "demandee_par": _nom(d.demandee_par), "date": d.created_at, "reponse": d.reponse, "repondue_par": _nom(d.repondue_par), "repondue_le": d.repondue_le,
            "cloturee_le": d.cloturee_le}


def validation_json(v, detail=False):
    s = v.suivi
    registre = EntreeRegistre.objects.filter(suivi=s).first()
    out = {"id": v.pk, "statut": v.statut, "statut_libelle": v.get_statut_display(), "fet": s.fiche.numero, "fet_id": s.fiche_id, "service": s.laboratoire.nom,
           "service_id": s.laboratoire_id, "registre": registre.numero if registre else None, "client": registre.client_raison_sociale if registre else None,
           "soumis_par": _nom(v.soumis_par), "soumis_le": v.soumis_le, "verifie_par": _nom(v.verifie_par), "verifie_le": v.verifie_le, "valide_par": _nom(v.valide_par),
           "valide_le": v.valide_le, "destinataire": v.destinataire_edition, "motif_renvoi": v.motif_renvoi, "soumis_par_id": v.soumis_par_id, "verifie_par_id": v.verifie_par_id,
           "updated_at": v.updated_at}
    if detail:
        out["preparation"] = services.preparation(v)
        out["etapes"] = [{"action": et.action, "libelle": et.get_action_display(), "auteur": _nom(et.auteur), "date": et.date_heure, "commentaire": et.commentaire} for et in v.etapes.select_related("auteur")]
        out["resultats"] = [{"echantillon": e.code_echantillon, "designation": e.designation,
                             "resultats": [{"parametre": r.parametre, "methode": r.methode, "unite": r.unite, "resultat": r.resultat, "specification": r.specification, "conforme": r.conforme,
                                            "analyste": _nom(r.analyste), "date": r.date_analyse} for r in e.resultats.filter(laboratoire=s.laboratoire)]}
                            for e in s.fiche.echantillons.filter(laboratoires=s.laboratoire).order_by("id")]
    return out


def rapport_json(r):
    v = ValidationResultats.objects.filter(suivi__fiche_id=r.fiche_id, suivi__laboratoire_id=r.laboratoire_id).first()
    dernier = r.envois.first()
    c = r.fiche.demande.client
    profil = getattr(c, "client_profile", None)
    return {"id": r.pk, "reference": r.reference, "statut": r.statut, "statut_libelle": r.get_statut_display(), "fet": r.fiche.numero, "demande": r.fiche.demande.numero, "service": r.laboratoire.nom,
            "client": getattr(profil, "raison_sociale", "") or c.get_full_name() or c.username, "email_client": c.email, "telephone_client": getattr(profil, "telephone", "") or "",
            "date_edition": r.date_edition, "date_remise": r.date_remise, "directeur_nom": r.directeur_nom, "destinataire": v.destinataire_edition if v else None,
            "valide_par": _nom(v.valide_par) if v else None, "valide_le": v.valide_le if v else None,
            "dernier_envoi": {"canal": dernier.get_canal_display(), "date": dernier.date_heure, "par": _nom(dernier.envoye_par), "succes": dernier.succes} if dernier else None,
            "envois": [{"canal": x.get_canal_display(), "date": x.date_heure, "par": _nom(x.envoye_par), "succes": x.succes, "destinataires": x.destinataires, "erreur": x.erreur} for x in r.envois.all()]}


class ReferencesView(APIView):
    permission_classes = [Lecture]

    def get(self, request):
        u = request.user
        return Response({"utilisateur": u.pk, "role": getattr(getattr(u, "client_profile", None), "role", None),
                         "droits": {"laboratoire": user_has_permission(u, "essais.manage"), "verifier": user_has_permission(u, "resultats.verifier"),
                                    "valider": user_has_permission(u, "resultats.valider"), "editer": user_has_permission(u, "rapports.editer") or user_has_permission(u, "echantillons.manage"),
                                    "reception": user_has_permission(u, "echantillons.manage")},
                         "signature": services.signature(u) is not None,
                         "services": [{"id": s.pk, "nom": s.nom} for s in Laboratoire.objects.all()],
                         "destinataires": [{"code": c, "libelle": l} for c, l in ValidationResultats.DESTINATAIRES],
                         "comptes_email": [{"id": c.pk, "libelle": f"{c.nom_affichage} <{c.adresse_email}>"} for c in CompteEmailLabo.objects.filter(utilisateur=u, actif=True)]})


# ---------------------------------------------------------------- Registre
def _filtrer_registre(request):
    _rattraper()
    p, qs = request.query_params, EntreeRegistre.objects.select_related("service", "fiche", "suivi__validation", "receptionne_par")
    if p.get("service"):
        qs = qs.filter(service_id=p["service"])
    if p.get("du"):
        qs = qs.filter(date_entree__date__gte=p["du"])
    if p.get("au"):
        qs = qs.filter(date_entree__date__lte=p["au"])
    if p.get("validation"):
        qs = qs.filter(suivi__validation__statut=p["validation"])
    if p.get("q"):
        q = p["q"]
        qs = qs.filter(Q(numero__icontains=q) | Q(client_raison_sociale__icontains=q) | Q(code_client__icontains=q) | Q(fiche__numero__icontains=q)
                       | Q(demande_numero__icontains=q) | Q(fiche__echantillons__code_echantillon__icontains=q)).distinct()
    return qs


class RegistreView(APIView):
    permission_classes = [Lecture]

    def get(self, request):
        return Response([entree_json(e) for e in _filtrer_registre(request)[:500]])


class EntreeView(APIView):
    permission_classes = [Lecture]

    def get(self, request, pk):
        return Response(entree_json(get_object_or_404(EntreeRegistre, pk=pk), True))

    def patch(self, request, pk):
        e = get_object_or_404(EntreeRegistre, pk=pk)
        if not user_has_permission(request.user, "essais.manage"):
            return Response({"detail": "Réservé au laboratoire."}, status=403)
        e.observations = request.data.get("observations", e.observations) or ""
        e.save(update_fields=["observations", "updated_at"])
        journaliser(request, "UPDATE", e)
        return Response(entree_json(e, True))


class RegistreExportView(APIView):
    permission_classes = [Lecture]

    def get(self, request):
        from openpyxl import Workbook
        from openpyxl.styles import Font

        wb = Workbook()
        ws = wb.active
        ws.title = "Registre du laboratoire"
        ws.append(["N° registre", "Date d'entrée", "Service", "FET", "Demande", "Client", "Code client", "Contact", "Nature", "Échantillons", "Paramètres demandés",
                   "Acceptation", "Réserves", "Reçu par", "Validation", "Observations"])
        for c in ws[1]:
            c.font = Font(bold=True)
        for e in _filtrer_registre(request):
            v = getattr(e.suivi, "validation", None)
            ws.append([e.numero, timezone.localtime(e.date_entree).strftime("%d/%m/%Y %H:%M"), e.service.nom, e.fiche.numero, e.demande_numero, e.client_raison_sociale, e.code_client,
                       e.client_contact, e.nature_objet, ", ".join(x["code"] for x in e.echantillons), " | ".join(f"{x['code']} : {x['parametres']}" for x in e.echantillons if x.get("parametres")),
                       e.acceptation, e.reserves, _nom(e.receptionne_par), v.get_statut_display() if v else "", e.observations])
        for col, w in zip("ABCDEFGHIJKLMNOP", (22, 17, 30, 18, 16, 30, 12, 28, 18, 30, 45, 13, 25, 20, 30, 30)):
            ws.column_dimensions[col].width = w
        buf = BytesIO()
        wb.save(buf)
        r = HttpResponse(buf.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        r["Content-Disposition"] = f'attachment; filename="registre-laboratoire-{timezone.localdate():%Y%m%d}.xlsx"'
        return r


# ---------------------------------------------------------------- Demandes de complément
class ComplementsView(APIView):
    permission_classes = [Lecture]

    def get(self, request):
        qs = DemandeComplement.objects.select_related("fiche", "service", "echantillon", "demandee_par", "repondue_par")
        if request.query_params.get("statut"):
            qs = qs.filter(statut=request.query_params["statut"])
        if request.query_params.get("fet"):
            qs = qs.filter(fiche_id=request.query_params["fet"])
        return Response([complement_json(d) for d in qs[:300]])

    def post(self, request):
        fiche = get_object_or_404(FicheExecutionTravaux, pk=request.data.get("fiche"))
        d = services.demander_complement(request.user, fiche, request.data)
        journaliser(request, "CREATE", d)
        return Response(complement_json(d), status=201)


class ComplementActionView(APIView):
    permission_classes = [Lecture]

    def post(self, request, pk, action):
        d = get_object_or_404(DemandeComplement, pk=pk)
        if action == "repondre":
            services.repondre_complement(d, request.user, request.data.get("reponse"), bool(request.data.get("fet_corrigee")))
        elif action == "cloturer":
            if not user_has_permission(request.user, "essais.manage"):
                return Response({"detail": "Le laboratoire clôture la demande après lecture de la réponse."}, status=403)
            services.cloturer_complement(d, request.user)
        else:
            return Response({"detail": "Action inconnue."}, status=404)
        journaliser(request, "OTHER", d, changements={"action": action})
        return Response(complement_json(d))


# ---------------------------------------------------------------- Validation des résultats
class ValidationsView(APIView):
    permission_classes = [Lecture]

    def get(self, request):
        _rattraper()
        qs = ValidationResultats.objects.select_related("suivi__fiche", "suivi__laboratoire", "soumis_par", "verifie_par", "valide_par")
        p = request.query_params
        if p.get("statut"):
            qs = qs.filter(statut__in=p["statut"].split(","))
        if p.get("service"):
            qs = qs.filter(suivi__laboratoire_id=p["service"])
        return Response([validation_json(v) for v in qs.order_by("-updated_at")[:300]])


class ValidationView(APIView):
    permission_classes = [Lecture]

    def get(self, request, pk):
        return Response(validation_json(get_object_or_404(ValidationResultats, pk=pk), True))


class ValidationActionView(APIView):
    permission_classes = [Lecture]

    def post(self, request, pk, action):
        v = get_object_or_404(ValidationResultats, pk=pk)
        c = request.data.get("commentaire", "")
        if action == "soumettre":
            services.soumettre(v, request.user, c)
        elif action == "verifier":
            services.verifier(v, request.user, c)
        elif action == "valider":
            services.valider(v, request.user, request.data.get("destinataire"), c)
        elif action == "renvoyer":
            services.renvoyer(v, request.user, request.data.get("motif"))
        else:
            return Response({"detail": "Action inconnue."}, status=404)
        journaliser(request, "OTHER", v.suivi.fiche, changements={"validation": action, "service": v.suivi.laboratoire.nom})
        return Response(validation_json(v, True))


# ---------------------------------------------------------------- Rapports : page de garde et envoi au client
class RapportsView(APIView):
    permission_classes = [Lecture]

    def get(self, request):
        qs = RapportEssaiLabo.objects.select_related("fiche__demande__client__client_profile", "laboratoire").prefetch_related("envois")
        if request.query_params.get("statut"):
            qs = qs.filter(statut__in=request.query_params["statut"].split(","))
        if request.query_params.get("q"):
            q = request.query_params["q"]
            qs = qs.filter(Q(reference__icontains=q) | Q(fiche__numero__icontains=q) | Q(fiche__demande__client__client_profile__raison_sociale__icontains=q))
        return Response([rapport_json(r) for r in qs.order_by("-updated_at")[:300]])


class RapportEnvoiView(APIView):
    permission_classes = [Lecture]

    def get(self, request, pk):
        r = get_object_or_404(RapportEssaiLabo, pk=pk)
        sujet, corps = envoi.message_par_defaut(r)
        return Response({**rapport_json(r), "sujet": sujet, "corps": corps})

    def post(self, request, pk, canal):
        r = get_object_or_404(RapportEssaiLabo, pk=pk)
        lien = None
        if canal == "espace":
            envoi.remettre_espace(r, request.user)
        elif canal == "email":
            envoi.envoyer_email(r, request.user, request.data)
        elif canal == "whatsapp":
            _, lien = envoi.lien_whatsapp(r, request.user, request.data.get("telephone"))
        else:
            raise ValidationError({"detail": "Canal inconnu."})
        r.refresh_from_db()
        journaliser(request, "OTHER", r, changements={"envoi": canal})
        return Response({**rapport_json(r), "lien_whatsapp": lien})


class TracabiliteView(APIView):
    permission_classes = [Lecture]

    def get(self, request):
        code = (request.query_params.get("code") or "").strip()
        if not code:
            raise ValidationError({"code": "Indiquez le code de l'échantillon."})
        res = services.tracabilite(code)
        if res is None:
            return Response({"detail": f"Aucun échantillon {code}."}, status=404)
        return Response(res)
