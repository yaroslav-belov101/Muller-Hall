"""Защита входа от подбора пароля.

Два счётчика на окно LOGIN_FAIL_WINDOW:
  * пара «IP + логин» — LOGIN_FAIL_LIMIT неудач блокируют вход только с этого адреса под этим логином;
    посторонний не может заблокировать сотруднику вход со своего адреса, подставив его логин;
  * весь IP — LOGIN_FAIL_IP_LIMIT неудач (перебор разных логинов) блокируют вход с адреса целиком.
"""
from django.conf import settings
from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.contrib.auth.views import LoginView
from django.dispatch import receiver

from . import ratelimit
from .request_common import client_ip


def _norm(username):
    return str(username or "").strip().lower()


def _pair_key(ip, username):
    return f"login-fail:pair:{ip}:{username}" if ip and username else None


def _ip_key(ip):
    return f"login-fail:ip:{ip}" if ip else None


def _ip(request):
    return client_ip(request) if request is not None else None


def is_locked(request, username):
    ip, username = _ip(request), _norm(username)
    pair, by_ip = _pair_key(ip, username), _ip_key(ip)
    window = settings.LOGIN_FAIL_WINDOW
    return bool(
        (pair and ratelimit.count(pair, window) >= settings.LOGIN_FAIL_LIMIT)
        or (by_ip and ratelimit.count(by_ip, window) >= settings.LOGIN_FAIL_IP_LIMIT)
    )


@receiver(user_login_failed)
def register_failure(sender, credentials, request=None, **kwargs):
    ip, username = _ip(request), _norm(credentials.get("username"))
    for key in (_pair_key(ip, username), _ip_key(ip)):
        if key:
            ratelimit.hit(key, settings.LOGIN_FAIL_WINDOW)


@receiver(user_logged_in)
def reset_pair_counter(sender, request, user, **kwargs):
    # Счётчик по IP не сбрасываем: иначе его можно обнулять входом в собственную учётку.
    # Every fresh password login must pass the second factor again.
    from .mfa import STAMP, PENDING, NEXT
    for name in (STAMP, PENDING, NEXT):
        request.session.pop(name, None)
    key = _pair_key(_ip(request), _norm(user.get_username()))
    if key:
        ratelimit.reset(key)


class ThrottledLoginView(LoginView):
    template_name = "registration/login.html"
    redirect_authenticated_user = True

    def post(self, request, *args, **kwargs):
        if is_locked(request, request.POST.get("username", "")):
            context = self.get_context_data(form=self.get_form(), locked=True)
            return self.render_to_response(context, status=429)
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        from django.shortcuts import redirect
        from .mfa import NEXT, profile_for, needs_factor, safe_next
        result = super().form_valid(form)
        profile = profile_for(self.request.user)
        if needs_factor(self.request, profile):
            self.request.session[NEXT] = safe_next(result.url)
            return redirect("staff_mfa_challenge" if profile else "staff_security")
        return result

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["lock_minutes"] = max(1, settings.LOGIN_FAIL_WINDOW // 60)
        return context
