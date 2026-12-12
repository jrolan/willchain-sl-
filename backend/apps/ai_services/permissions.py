"""
Permission classes for Module 7: AI Services & Document Intelligence.
Restricts access to case initiators, authorized assigned lawyers, and administrators.
"""

from rest_framework.permissions import BasePermission

from apps.accounts.models import User
from apps.verification.permissions import is_assigned_lawyer, lawyer_case_scope_is_authorized


class CanViewOCRAnalysis(BasePermission):
    """
    Object-level permission allowing read access to OCR extraction results for:
    1. Case initiator
    2. Assigned lawyer within authorized scope
    3. System administrator
    """
    message = 'You do not have permission to view OCR document analysis for this case.'

    def has_permission(self, request, view):
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.account_status == User.AccountStatus.ACTIVE
        )

    def has_object_permission(self, request, view, obj):
        user = request.user
        if not user or not user.is_authenticated:
            return False

        case = getattr(obj, 'case', None)
        if case is None:
            if hasattr(obj, 'initiator_id') and hasattr(obj, 'assigned_lawyer_id'):
                case = obj
            elif hasattr(obj, 'evidence') and hasattr(obj.evidence, 'case'):
                case = obj.evidence.case

        if not case:
            return False

        if user.role == User.Role.ADMINISTRATOR:
            return True

        if case.initiator_id == user.pk:
            return True

        if is_assigned_lawyer(case, user) and lawyer_case_scope_is_authorized(case, user):
            return True

        return False


class CanManageOCR(BasePermission):
    """
    Permission to retry or manually trigger OCR processing.
    Restricted to assigned lawyer and system administrator.
    """
    message = 'Only the assigned lawyer or an administrator can manage OCR processing.'

    def has_permission(self, request, view):
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.account_status == User.AccountStatus.ACTIVE
        )

    def has_object_permission(self, request, view, obj):
        user = request.user
        if not user or not user.is_authenticated:
            return False

        if user.role == User.Role.ADMINISTRATOR:
            return True

        case = getattr(obj, 'case', None)
        if case is None:
            if hasattr(obj, 'initiator_id') and hasattr(obj, 'assigned_lawyer_id'):
                case = obj
            elif hasattr(obj, 'evidence') and hasattr(obj.evidence, 'case'):
                case = obj.evidence.case

        if not case:
            return False

        return is_assigned_lawyer(case, user) and lawyer_case_scope_is_authorized(case, user)
