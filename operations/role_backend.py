from django.contrib.auth.backends import ModelBackend
from .roles import ROLES, staff_role


class PositionBackend(ModelBackend):
    """Права приложения определяются одной должностью, а не случайным объединением групп."""
    def get_user_permissions(self, user_obj, obj=None):
        return super().get_user_permissions(user_obj, obj) if user_obj.is_superuser else set()

    def get_group_permissions(self, user_obj, obj=None):
        if obj is not None or not user_obj.is_authenticated or not user_obj.is_active:
            return set()
        if user_obj.is_superuser:
            return super().get_group_permissions(user_obj, obj)
        return {"operations." + perm for perm in ROLES.get(staff_role(user_obj), ())}

    def get_all_permissions(self, user_obj, obj=None):
        if user_obj.is_superuser:
            return super().get_all_permissions(user_obj, obj)
        return self.get_group_permissions(user_obj, obj)
