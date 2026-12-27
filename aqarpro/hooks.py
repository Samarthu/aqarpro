app_name = "aqarpro"
app_title = "Aqarpro Solutions"
app_publisher = "samarth.upare@com"
app_description = "property app"
app_email = "samarthupare1935@gmail.com"
app_license = "mit"

# Apps
# ------------------

required_apps = ["crm", "whatsapp"]

fixtures = [
	{
		"dt": "Custom Field",
		"filters": [["name", "in", ["CRM Organization-custom_aqarpro_section", "CRM Organization-custom_org_type", "CRM Organization-custom_moj_license", "CRM Organization-custom_subscription", "CRM Organization-custom_feed_token", "CRM Lead-custom_aqarpro_section", "CRM Lead-custom_organization", "CRM Lead-custom_property", "CRM Lead-custom_project", "CRM Lead-custom_source_portal", "CRM Lead-custom_external_lead_id", "CRM Lead-custom_whatsapp_notified", "CRM Lead-custom_utm_campaign", "CRM Deal-custom_aqarpro_section", "CRM Deal-custom_organization", "CRM Deal-custom_property", "CRM Deal-custom_commission_amount", "User-custom_aqarpro_section", "User-custom_default_crm_organization", "User-custom_onboarding_dismissed_at", "User-custom_email_verified", "User-custom_email_verification_key", "User-custom_current_email", "User-custom_verified_mobile", "User-custom_two_factor_enabled", "User-custom_recovery_codes", "User-custom_google_sub", "User-custom_apple_sub", "CRM Lead-custom_first_response_due", "CRM Organization-custom_name_ar", "CRM Organization-custom_country", "CRM Organization-custom_business_name", "CRM Organization-custom_org_status", "CRM Organization-custom_verification_status", "CRM Organization-custom_brand_name", "CRM Organization-custom_requested_domain", "CRM Organization-custom_domain_preview", "CRM Organization-custom_settings", "CRM Organization-custom_revision", "CRM Lead-custom_stage", "CRM Lead-custom_priority", "CRM Lead-custom_qualification", "CRM Lead-custom_qualification_note", "CRM Lead-custom_reply_allowed", "CRM Lead-custom_consent_at", "CRM Lead-custom_preferred_channel", "CRM Lead-custom_source_at", "CRM Lead-custom_destination", "CRM Lead-custom_campaign", "CRM Lead-custom_attribution", "WA Message-custom_ai_reply"]]],
	},
]

add_to_apps_screen = [
	{
		"name": "aqarpro",
		"logo": "/assets/aqarpro/images/logo.svg",
		"title": "AqarPro",
		"route": "/desk",
		"desk_route": "/desk/aqar-properties",
		"has_permission": "aqarpro.api.permission.has_app_permission",
	}
]

# The dock, the rail down the left of the desk, is a document rather than a hook. Author it in
# Manage Dock on a developer-mode site and press Export to App, and it is written to
# `aqarpro/dock/aqarpro/aqarpro.json` for git to carry. An app that ships none has no
# rail: its sidebar gets a switcher in the header instead.
#
# A companion app, one that extends a host app rather than standing on its own, says so with
# `mount_on` on that same record, and its entries are appended to the host's rail. Mounting keeps
# the companion off the apps screen, so it takes precedence over any add_to_apps_screen above.

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/aqarpro/css/aqarpro.css"
# app_include_js = "/assets/aqarpro/js/aqarpro.js"

# include js, css files in header of web template
# web_include_css = "/assets/aqarpro/css/aqarpro.css"
# web_include_js = "/assets/aqarpro/js/aqarpro.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "aqarpro/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
doctype_js = {"CRM Organization": "public/js/crm_organization.js"}
# doctype_list_js = {"doctype" : "public/js/doctype_list.js"}
# doctype_kanban_js = {"doctype" : "public/js/doctype_kanban.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "aqarpro/public/icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# automatically load and sync documents of this doctype from downstream apps
# importable_doctypes = [doctype_1]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "aqarpro.utils.jinja_methods",
# 	"filters": "aqarpro.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "aqarpro.install.before_install"
after_install = "aqarpro.install.after_install"
after_migrate = ["aqarpro.install.after_migrate"]

# Uninstallation
# ------------

# before_uninstall = "aqarpro.uninstall.before_uninstall"
# after_uninstall = "aqarpro.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "aqarpro.utils.before_app_install"
# after_app_install = "aqarpro.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "aqarpro.utils.before_app_uninstall"
# after_app_uninstall = "aqarpro.utils.after_app_uninstall"

# Build
# ------------------
# To hook into the build process

# after_build = "aqarpro.build.after_build"

# To hook into the build process of other apps
# The list of apps being built is passed as an argument

# after_app_build = "aqarpro.build.after_app_build"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "aqarpro.notifications.get_notification_config"

# Awesome Bar
# -----------
# Extra search results: list of dicts with label, description, route, index.
# route: ["List", "ToDo"], "/desk/docs/some/page", or "https://example.com"
# awesomebar_search = ["aqarpro.search.awesomebar_results"]

# Permissions
# -----------
# Permissions evaluated in scripted ways

permission_query_conditions = {
	"Aqar Property": "aqarpro.permissions.property.get_permission_query_conditions",
	"Aqar Project": "aqarpro.permissions.org_scoped.aqar_project_pqc",
	"Aqar Connector Config": "aqarpro.permissions.connector.get_permission_query_conditions",
	"Aqar Subscription": "aqarpro.permissions.subscription.get_permission_query_conditions",
	"Aqar Syndication Log": "aqarpro.permissions.syndication.get_permission_query_conditions",
	"Aqar Membership": "aqarpro.permissions.org_scoped.aqar_membership_pqc",
	"Aqar Audit Event": "aqarpro.permissions.org_scoped.aqar_audit_event_pqc",
	"Aqar Verification": "aqarpro.permissions.org_scoped.aqar_verification_pqc",
	"Aqar Property Revision": "aqarpro.permissions.org_scoped.aqar_property_revision_pqc",
	"Aqar Publishing Job": "aqarpro.permissions.org_scoped.aqar_publishing_job_pqc",
	"Aqar Feed Access": "aqarpro.permissions.org_scoped.aqar_feed_access_pqc",
	"Aqar Feed Fetch Log": "aqarpro.permissions.org_scoped.aqar_feed_fetch_log_pqc",
	"Aqar Lead Routing": "aqarpro.permissions.org_scoped.aqar_lead_routing_pqc",
	"Aqar Lead Event Receipt": "aqarpro.permissions.org_scoped.aqar_lead_event_receipt_pqc",
	"Aqar Lead Assignment": "aqarpro.permissions.org_scoped.aqar_lead_assignment_pqc",
	"Aqar Lead Message": "aqarpro.permissions.org_scoped.aqar_lead_message_pqc",
	"Aqar Viewing": "aqarpro.permissions.org_scoped.aqar_viewing_pqc",
	"Aqar Channel Cost": "aqarpro.permissions.org_scoped.aqar_channel_cost_pqc",
	"Aqar Campaign": "aqarpro.permissions.org_scoped.aqar_campaign_pqc",
	"Aqar AI Request Log": "aqarpro.permissions.org_scoped.aqar_ai_request_log_pqc",
	"CRM Lead": "aqarpro.permissions.org_scoped.crm_lead_pqc",
}

has_permission = {
	"Aqar Property": "aqarpro.permissions.property.has_permission",
	"Aqar Project": "aqarpro.permissions.org_scoped.aqar_project_has_permission",
	"Aqar Connector Config": "aqarpro.permissions.connector.has_permission",
	"Aqar Subscription": "aqarpro.permissions.subscription.has_permission",
	"Aqar Syndication Log": "aqarpro.permissions.syndication.has_permission",
	"Aqar Membership": "aqarpro.permissions.org_scoped.aqar_membership_has_permission",
	"Aqar Audit Event": "aqarpro.permissions.org_scoped.aqar_audit_event_has_permission",
	"Aqar Verification": "aqarpro.permissions.org_scoped.aqar_verification_has_permission",
	"Aqar Property Revision": "aqarpro.permissions.org_scoped.aqar_property_revision_has_permission",
	"Aqar Publishing Job": "aqarpro.permissions.org_scoped.aqar_publishing_job_has_permission",
	"Aqar Feed Access": "aqarpro.permissions.org_scoped.aqar_feed_access_has_permission",
	"Aqar Feed Fetch Log": "aqarpro.permissions.org_scoped.aqar_feed_fetch_log_has_permission",
	"Aqar Lead Routing": "aqarpro.permissions.org_scoped.aqar_lead_routing_has_permission",
	"Aqar Lead Event Receipt": "aqarpro.permissions.org_scoped.aqar_lead_event_receipt_has_permission",
	"Aqar Lead Assignment": "aqarpro.permissions.org_scoped.aqar_lead_assignment_has_permission",
	"Aqar Lead Message": "aqarpro.permissions.org_scoped.aqar_lead_message_has_permission",
	"Aqar Viewing": "aqarpro.permissions.org_scoped.aqar_viewing_has_permission",
	"Aqar Channel Cost": "aqarpro.permissions.org_scoped.aqar_channel_cost_has_permission",
	"Aqar Campaign": "aqarpro.permissions.org_scoped.aqar_campaign_has_permission",
	"Aqar AI Request Log": "aqarpro.permissions.org_scoped.aqar_ai_request_log_has_permission",
	"CRM Lead": "aqarpro.permissions.org_scoped.crm_lead_has_permission",
}

on_login = "aqarpro.utils.two_factor.enforce"

# Document Events
# ---------------
# Hook on document methods and events

doc_events = {
	"User": {
		"validate": "aqarpro.utils.identity.keep_current_email",
	},
	"CRM Organization": {
		"before_insert": "aqarpro.integrations.crm_organization.ensure_feed_token",
		"validate": [
			"aqarpro.integrations.crm_organization.ensure_feed_token",
			"aqarpro.integrations.crm_organization.protect_review_fields",
		],
	},
	"CRM Lead": {
		"validate": "aqarpro.integrations.crm_organization.validate_crm_lead",
		"after_insert": "aqarpro.integrations.whatsapp.enqueue_new_lead_notifications",
	},
	"Aqar Connector Config": {
		"validate": "aqarpro.utils.quotas.validate_connector_config",
	},
	"WA Message": {
		"on_submit": "aqarpro.integrations.whatsapp_inbound.handle_incoming",
		"after_insert": "aqarpro.assistant.inbound.on_message",
	},
}

# Scheduled Tasks
# ---------------

scheduler_events = {
	"hourly": [
		"aqarpro.connectors.dispatcher.run_scheduled_connector_sync",
		"aqarpro.assistant.reminders.run",
	],
	"daily": [
		"aqarpro.utils.quotas.roll_all_periods",
	],
}

# Testing
# -------

# before_tests = "aqarpro.install.before_tests"

# Extend DocType Class
# ------------------------------
#
# Specify custom mixins to extend the standard doctype controller.
# extend_doctype_class = {
# 	"Task": "aqarpro.custom.task.CustomTaskMixin"
# }

# Overriding Methods
# ------------------------------
#
# override_whitelisted_methods = {
# 	"frappe.desk.doctype.event.event.get_events": "aqarpro.event.get_events"
# }
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "aqarpro.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["aqarpro.utils.before_request"]
# after_request = ["aqarpro.utils.after_request"]

# Job Events
# ----------
# before_job = ["aqarpro.utils.before_job"]
# after_job = ["aqarpro.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"aqarpro.auth.validate"
# ]

# on_social_login = "aqarpro.auth.on_social_login"

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }

# Translation
# ------------
# List of apps whose translatable strings should be excluded from this app's translations.
# ignore_translatable_strings_from = []

# A cache clear (any rename or migrate does one) must not drop codes people are typing, nor forget wrong tries.
persistent_cache_keys = ["aqar_code", "aqar_auth_", "aqar_2fa_", "aqar_password_", "aqar_oauth", "aqar_new_org", "aqar_wa_"]
