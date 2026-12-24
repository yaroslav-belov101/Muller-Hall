from django import forms

from .menu_data import normalize_photo
from .models import MenuGroup, MenuItem, MenuSection


class VersionedMenuForm(forms.ModelForm):
    version = forms.CharField(required=False, widget=forms.HiddenInput())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.initial["version"] = self.instance.updated_at.isoformat()
        self.fields["position"].help_text = "Меньше число — выше в списке. Например: 10, 20, 30."
        self.fields["position"].widget.attrs.update({"min": 0, "max": 1000000})

    def clean_position(self):
        value = self.cleaned_data["position"]
        if value > 1000000:
            raise forms.ValidationError("Порядок не должен превышать 1 000 000.")
        return value


class MenuGroupForm(VersionedMenuForm):
    class Meta:
        model = MenuGroup
        fields = ["title", "subtitle", "position", "is_visible"]


class MenuSectionForm(VersionedMenuForm):
    class Meta:
        model = MenuSection
        fields = ["group", "title", "note", "position", "is_visible"]


class MenuItemForm(VersionedMenuForm):
    photo_upload = forms.FileField(label="Новая фотография", required=False,
        help_text="JPEG, PNG или WebP до 8 МБ. Фото будет автоматически уменьшено до 1200 px.",
        widget=forms.ClearableFileInput(attrs={"accept": "image/jpeg,image/png,image/webp"}))
    remove_photo = forms.BooleanField(label="Удалить текущую фотографию", required=False)

    class Meta:
        model = MenuItem
        fields = ["section", "name", "description", "nutrition", "allergens", "weight", "price", "position",
                  "vegan", "is_visible", "is_stopped"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 4}),
            "price": forms.NumberInput(attrs={"min": "0.01", "step": "0.01", "inputmode": "decimal"}),
        }
        help_texts = {"price": "Оставьте пустым, если блюдо входит в набор или не имеет отдельной цены."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["section"].queryset = MenuSection.objects.select_related("group").order_by(
            "group__position", "group_id", "position", "pk")
        if not self.instance.photo_hash:
            self.fields.pop("remove_photo")

    def clean_photo_upload(self):
        upload = self.cleaned_data.get("photo_upload")
        return normalize_photo(upload) if upload else None

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("photo_upload") and cleaned.get("remove_photo"):
            self.add_error("remove_photo", "Выберите замену или удаление фотографии, но не оба действия сразу.")
        return cleaned
