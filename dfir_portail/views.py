"""API du portail des entreprises clientes (/api/dfir/portail/) et de sa gestion par la DFIR (/api/dfir/portail/gestion/)."""
from django.contrib.auth.models import User
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import permissions
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken

from core.models import Document, DocumentLog
from dfir_participants.models import ContactEntreprise, EntrepriseDFIR
from dfir_socle import ged as dfir_ged
from dfir_socle import services as socle
from workflow.audit import journaliser

from . import services
from .models import CompteEntreprise, DemandePortail, PartageClient


# ====================================================================== Côté entreprise
class ComptePortail(permissions.BasePermission):
    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated and services.compte_de(request.user))


class LoginView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request):
        email, mdp = (request.data.get("email") or "").strip(), request.data.get("password") or ""
        u = User.objects.filter(email__iexact=email).first()
        if u is None or not hasattr(u, "compte_entreprise_dfir") or not u.is_active or not u.check_password(mdp):
            return Response({"detail": "Adresse e-mail ou mot de passe incorrect."}, status=401)
        c = u.compte_entreprise_dfir
        if not c.actif or not c.entreprise.actif:
            return Response({"detail": "Cet accès est désactivé : contactez la DFIR."}, status=401)
        c.derniere_connexion = timezone.now()
        c.save(update_fields=["derniere_connexion"])
        r = RefreshToken.for_user(u)
        return Response({"tokens": {"access": str(r.access_token), "refresh": str(r)}, "compte": moi(c)})


class MotDePasseView(APIView):
    """Activation d'un accès invité et réinitialisation : même lien (uid, jeton), même écran."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request):
        d = request.data
        if d.get("email") is not None and not d.get("uid"):
            services.mot_de_passe_oublie(d.get("email"))
            return Response({"detail": "Si un accès existe pour cette adresse, un lien vient d'être envoyé."})
        services.definir_mot_de_passe(str(d.get("uid") or ""), str(d.get("token") or ""), str(d.get("new_password") or ""))
        return Response({"detail": "Mot de passe défini : vous pouvez vous connecter."})


def moi(c):
    e = c.entreprise
    return {"id": c.pk, "nom": c.user.get_full_name() or c.user.username, "email": c.user.email, "fonction": c.contact.fonction if c.contact else "",
            "entreprise": {"id": e.pk, "nom": e.nom, "secteur": e.secteur_activite, "ville": e.ville}}


class MoiView(APIView):
    permission_classes = [ComptePortail]

    def get(self, request):
        c = services.compte_de(request.user)
        e = c.entreprise
        return Response({**moi(c), "resume": {"dossiers": len(services.dossiers(e)), "demandes": len(services.demandes(e)), "devis": services.devis_partages(e).count(),
                                              "documents": services.documents_partages(e).count(), "attestations": services.attestations(e).count(),
                                              "evaluations_a_remplir": sum(1 for x in services.evaluations(e) if not x["repondu"])}})


class DossiersView(APIView):
    permission_classes = [ComptePortail]

    def get(self, request):
        return Response(services.dossiers(services.compte_de(request.user).entreprise))


class DemandesView(APIView):
    permission_classes = [ComptePortail]

    def get(self, request):
        return Response({"demandes": services.demandes(services.compte_de(request.user).entreprise), "catalogue": services.catalogue()})

    def post(self, request):
        c = services.compte_de(request.user)
        type_demande = request.data.get("type")
        if type_demande == "formation":
            d = services.demander_formation(c, request.data)
            return Response({"numero": d.numero, "objet": d.intitule}, status=201)
        if type_demande == "assistance":
            d = services.demander_assistance(c, request.data)
            return Response({"numero": d.numero, "objet": d.objet}, status=201)
        raise ValidationError({"type": "Type de demande : formation ou assistance."})


class DevisView(APIView):
    permission_classes = [ComptePortail]

    def get(self, request):
        return Response([services.devis_json(d) for d in services.devis_partages(services.compte_de(request.user).entreprise)])


class DevisPdfView(APIView):
    permission_classes = [ComptePortail]

    def get(self, request, pk):
        from revenue import exports

        d = get_object_or_404(services.devis_partages(services.compte_de(request.user).entreprise), pk=pk)
        rep = HttpResponse(exports.devis_pdf(d), content_type="application/pdf")
        rep["Content-Disposition"] = f'inline; filename="devis-{d.numero or d.pk}.pdf"'
        return rep


class DocumentsView(APIView):
    permission_classes = [ComptePortail]

    def get(self, request):
        return Response([{"id": d.pk, "reference": d.reference, "titre": d.titre, "categorie": d.categorie.nom if d.categorie else "", "date": d.date_document or d.created_at.date(),
                          "taille": d.taille_fichier, "type": d.type_fichier} for d in services.documents_partages(services.compte_de(request.user).entreprise)])


class DocumentTelechargerView(APIView):
    permission_classes = [ComptePortail]

    def get(self, request, pk):
        d = get_object_or_404(services.documents_partages(services.compte_de(request.user).entreprise), pk=pk)
        DocumentLog.objects.create(document=d, utilisateur=request.user, action="consultation", details=f"Téléchargé depuis le portail ({services.compte_de(request.user).entreprise.nom})")
        return FileResponse(d.fichier.open("rb"), as_attachment=True, filename=d.nom_fichier_original.split("/")[-1] or f"{d.reference}.pdf")


class AttestationsView(APIView):
    permission_classes = [ComptePortail]

    def get(self, request):
        return Response([services.attestation_json(c) for c in services.attestations(services.compte_de(request.user).entreprise)])


class AttestationPdfView(APIView):
    permission_classes = [ComptePortail]

    def get(self, request, pk):
        from dfir_formations.documents import attestation_pdf

        c = get_object_or_404(services.attestations(services.compte_de(request.user).entreprise), pk=pk)
        rep = HttpResponse(attestation_pdf(c), content_type="application/pdf")
        rep["Content-Disposition"] = f'inline; filename="{c.numero}.pdf"'
        return rep


class EvaluationsView(APIView):
    permission_classes = [ComptePortail]

    def get(self, request):
        return Response(services.evaluations(services.compte_de(request.user).entreprise))


# ====================================================================== Gestion par la DFIR
class Gestion(permissions.BasePermission):
    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated and services.peut_gerer(request.user))


def compte_json(c):
    return {"id": c.pk, "nom": c.user.get_full_name() or c.user.username, "email": c.user.email, "entreprise": c.entreprise.nom, "entreprise_id": c.entreprise_id,
            "fonction": c.contact.fonction if c.contact else "", "actif": c.actif, "active": c.user.has_usable_password(), "invite_le": c.invite_le, "derniere_connexion": c.derniere_connexion}


class GReferencesView(APIView):
    permission_classes = [Gestion]

    def get(self, request):
        return Response({"entreprises": [{"id": e.pk, "nom": e.nom, "tiers": e.tiers_id, "contacts": [{"id": c.pk, "nom": c.nom, "fonction": c.fonction, "email": c.email} for c in e.contacts.all()]}
                                         for e in EntrepriseDFIR.objects.filter(actif=True).prefetch_related("contacts").order_by("nom")]})


class GComptesView(APIView):
    permission_classes = [Gestion]

    def get(self, request):
        return Response([compte_json(c) for c in CompteEntreprise.objects.select_related("user", "entreprise", "contact")])

    def post(self, request):
        d = request.data
        e = get_object_or_404(EntrepriseDFIR, pk=d.get("entreprise"))
        contact = get_object_or_404(ContactEntreprise, pk=d["contact"]) if d.get("contact") else None
        c = services.inviter(request.user, e, d.get("nom"), d.get("email"), contact)
        journaliser(request, "CREATE", c, changements={"entreprise": e.nom, "email": c.user.email})
        return Response(compte_json(c), status=201)


class GCompteActionView(APIView):
    permission_classes = [Gestion]

    def post(self, request, pk, action):
        c = get_object_or_404(CompteEntreprise, pk=pk)
        if action == "desactiver":
            c.actif = False
            c.save(update_fields=["actif"])
        elif action == "reactiver":
            c.actif = True
            c.save(update_fields=["actif"])
        elif action == "renvoyer":
            services.renvoyer_invitation(c)
        elif action == "reinitialiser":
            services.mot_de_passe_oublie(c.user.email)
        else:
            raise ValidationError({"action": "Action inconnue."})
        journaliser(request, "UPDATE", c, changements={"action": action})
        return Response(compte_json(c))


class GPartagesView(APIView):
    permission_classes = [Gestion]

    def get(self, request):
        qs = PartageClient.objects.select_related("entreprise", "devis", "document", "partage_par")
        if request.query_params.get("entreprise"):
            qs = qs.filter(entreprise_id=request.query_params["entreprise"])
        return Response([{"id": p.pk, "entreprise": p.entreprise.nom, "type": "devis" if p.devis_id else "document", "libelle": (p.devis.numero + " · " + p.devis.objet) if p.devis_id else p.document.titre,
                          "message": p.message, "par": (p.partage_par.get_full_name() or p.partage_par.username) if p.partage_par else None, "date": p.created_at} for p in qs[:300]])

    def post(self, request):
        from revenue.models import Devis

        d = request.data
        e = get_object_or_404(EntrepriseDFIR, pk=d.get("entreprise"))
        devis = get_object_or_404(Devis, pk=d["devis"]) if d.get("devis") else None
        doc = None
        if d.get("document"):
            doc = get_object_or_404(Document, pk=d["document"])
            if not dfir_ged.peut_voir(request.user, doc):
                raise PermissionDenied("Vous n'avez pas accès à ce document.")
        p = services.partager(request.user, e, devis, doc, d.get("message", ""))
        journaliser(request, "CREATE", p, changements={"entreprise": e.nom, "devis": devis.numero if devis else None, "document": doc.reference if doc else None})
        return Response({"id": p.pk}, status=201)


class GPartageDetailView(APIView):
    permission_classes = [Gestion]

    def delete(self, request, pk):
        p = get_object_or_404(PartageClient, pk=pk)
        journaliser(request, "DELETE", p, changements={"entreprise": p.entreprise.nom})
        p.delete()
        return Response(status=204)


class GPartageablesView(APIView):
    """Devis (de l'entreprise, validés) et documents (non confidentiels, visibles par l'agent) que l'on peut mettre à disposition."""
    permission_classes = [Gestion]

    def get(self, request):
        from revenue.models import Devis

        e = get_object_or_404(EntrepriseDFIR, pk=request.query_params.get("entreprise"))
        devis = Devis.objects.filter(tiers_id=e.tiers_id, direction=socle.direction_dfir(), statut__in=services.DEVIS_VISIBLES) if e.tiers_id else Devis.objects.none()
        docs = Document.objects.filter(dfir_ged.q_dfir() & dfir_ged.visibilite(request.user), est_supprime=False).exclude(confidentialite="confidentiel").order_by("-created_at")[:200]
        return Response({"devis": [{"id": d.pk, "libelle": f"{d.numero} · {d.objet}", "statut": d.get_statut_display()} for d in devis],
                         "documents": [{"id": d.pk, "libelle": f"{d.reference} · {d.titre}"} for d in docs]})


class GDemandesView(APIView):
    permission_classes = [Gestion]

    def get(self, request):
        out = []
        for p in DemandePortail.objects.select_related("entreprise", "compte__user", "demande_formation", "demande_assistance")[:200]:
            d = p.demande_formation or p.demande_assistance
            out.append({"id": p.pk, "entreprise": p.entreprise.nom, "type": "Formation" if p.demande_formation_id else "Assistance technique", "numero": d.numero,
                        "objet": getattr(d, "intitule", None) or d.objet, "statut": services.STATUT_DEMANDE.get(d.statut, d.statut), "statut_interne": d.statut,
                        "par": (p.compte.user.get_full_name() if p.compte else None), "date": p.created_at,
                        "lien": "/dfir/gestion-formations#demandes" if p.demande_formation_id else "/dfir/assistance-technique#demandes"})
        return Response(out)
