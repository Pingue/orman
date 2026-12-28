"""OAuth 2.1 sign-in for the MCP endpoint, built on allauth's identity provider.

MCP clients such as Claude discover this by themselves: an unauthenticated
request to /mcp/ gets a 401 pointing at the protected resource metadata
(RFC 9728), which names this site as its own authorization server. The client
then sends the user to log in and approve access, and calls /mcp/ with the
resulting access token.

Only OAuth is offered, not OpenID Connect: there is no "openid" scope, so no
ID tokens are issued and no signing key has to be configured.

Clients identify themselves with a Client ID Metadata Document: their client_id
is an https URL describing them. Only URLs matching
settings.MCP_OAUTH_CLIENT_URL_PREFIXES are accepted.
"""
from allauth.idp.oidc.adapter import DefaultOIDCAdapter
from allauth.idp.oidc.models import Token
from django.conf import settings
from django.http import Http404, JsonResponse
from django.urls import reverse
from django.views.decorators.http import require_GET

MCP_SCOPE = "mcp"


class MCPOAuthAdapter(DefaultOIDCAdapter):
    def is_cimd_url_allowed(self, url):
        return url.startswith(tuple(settings.MCP_OAUTH_CLIENT_URL_PREFIXES))

    def populate_server_metadata(self, data):
        # Advertise only what is really usable here (see `disabled` below).
        for key in ("device_authorization_endpoint", "end_session_endpoint", "userinfo_endpoint"):
            data.pop(key, None)
        data["grant_types_supported"] = ["authorization_code", "refresh_token"]
        data["response_types_supported"] = ["code"]


def disabled(request):
    """Shadows allauth endpoints that MCP sign-in doesn't use.

    The device flow in particular lets an attacker start a login and talk
    somebody else into approving it."""
    raise Http404


def _mcp_urls(request):
    url = request.build_absolute_uri(reverse("mcp_endpoint"))
    return [url, url.rstrip("/")]


@require_GET
def protected_resource_metadata(request, slash="/"):
    """RFC 9728 metadata. Clients require `resource` to equal the URL the user
    typed, so /mcp and /mcp/ each have their own document."""
    response = JsonResponse({
        "resource": _mcp_urls(request)[0].rstrip("/") + slash,
        "authorization_servers": [request.build_absolute_uri("/").rstrip("/")],
        "scopes_supported": [MCP_SCOPE],
        "bearer_methods_supported": ["header"],
        "resource_name": f"{settings.SITE_NAME} MCP server",
    })
    response["Access-Control-Allow-Origin"] = "*"
    return response


def www_authenticate(request, error=None):
    """The 401 challenge that tells an MCP client where to start signing in."""
    name = "mcp_resource_metadata" if request.path.endswith("/") else "mcp_resource_metadata_noslash"
    parts = [
        f'resource_metadata="{request.build_absolute_uri(reverse(name))}"',
        f'scope="{MCP_SCOPE}"',
    ]
    if error:
        parts.append(f'error="{error}"')
    return "Bearer " + ", ".join(parts)


def person_for_access_token(request, value):
    """The active Person an OAuth access token belongs to, or None."""
    token = Token.objects.lookup(Token.Type.ACCESS_TOKEN, value)
    # is_valid() also rejects inactive users, and tokens issued before the
    # user last changed their password.
    if token is None or token.user is None or not token.is_valid():
        return None
    if MCP_SCOPE not in token.get_scopes():
        return None
    resources = token.get_resources()
    if resources and not set(resources) & set(_mcp_urls(request)):
        return None  # issued for some other service
    return token.user


def connected_clients(person):
    """OAuth clients that currently hold a usable grant from this person."""
    tokens = (
        Token.objects.valid()
        .filter(user=person, type__in=[Token.Type.ACCESS_TOKEN, Token.Type.REFRESH_TOKEN])
        .select_related("client")
    )
    clients = {t.client_id: t.client for t in tokens if t.client and t.is_valid()}
    return sorted(clients.values(), key=lambda c: c.name)


def disconnect_client(person, client_id):
    Token.objects.filter(user=person, client_id=client_id).delete()
