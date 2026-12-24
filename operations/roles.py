"""Должности персонала. Одна должность на сотрудника; лишние группы не дают доступа."""
CHIEF = "Главный администратор"
ADMIN = "Администратор"
BARTENDER = "Бармен"
WAITER = "Официант"

MENU_VIEW = ("view_menuitem", "view_menugroup", "view_menusection")
DAILY = ("view_guestrequest", "change_guestrequest", "view_halltable", "serve_hall",
         "view_customer", "change_customer", "view_bookingnotice", "set_menu_stoplist", "manage_menu_stock", "configure_menu_stock", "view_serviceorder", "manage_serviceorder", "prepare_serviceorder", *MENU_VIEW)
ROLES = {
    CHIEF: (*DAILY, "view_analytics", "manage_staff", "export_guestrequest", "view_changelog",
            "add_halltable", "change_halltable", "delete_halltable",
            "add_menugroup", "change_menugroup", "delete_menugroup",
            "add_menusection", "change_menusection", "delete_menusection",
            "add_menuitem", "change_menuitem", "delete_menuitem"),
    ADMIN: DAILY,
    BARTENDER: (*MENU_VIEW, "set_menu_stoplist", "manage_menu_stock", "prepare_serviceorder", "view_serviceorder", "manage_serviceorder"),
    WAITER: (*MENU_VIEW, "view_halltable", "serve_hall", "view_serviceorder", "manage_serviceorder"),
}


def staff_role(user):
    if not user.is_authenticated or not user.is_staff or not user.is_active:
        return None
    if user.is_superuser:
        return CHIEF
    if not hasattr(user, "_muller_role"):
        roles = list(user.groups.filter(name__in=ROLES).values_list("name", flat=True))
        user._muller_role = roles[0] if len(roles) == 1 else None
    return user._muller_role

