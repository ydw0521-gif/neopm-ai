from rest_framework.test import force_authenticate

from .models import User


class DebugImpersonation:
    """Exercise the same force-authenticate behavior as the legacy middleware."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.GET.get('debug'):
            force_authenticate(request, user=User.objects.get(pk=request.GET['debug']))
        return self.get_response(request)
