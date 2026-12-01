from django.shortcuts import redirect


class PasswordChangeGuard:
    """Prevent Django admin session access before the initial password is changed."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path.startswith('/admin/') and getattr(request.user, 'must_change_password', False):
            return redirect('/')
        return self.get_response(request)
