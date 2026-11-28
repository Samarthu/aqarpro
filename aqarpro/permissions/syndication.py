from aqarpro.utils import tenant

_DOCTYPE = "Aqar Syndication Log"


def get_permission_query_conditions(user=None, doctype=None, **kwargs):
	return tenant.get_permission_query_conditions(_DOCTYPE, "organization", user)


def has_permission(doc, ptype, user=None):
	return tenant.has_org_document_permission(doc, "organization", user)