from django.db.models import Q
from django.views.generic import CreateView, ListView, UpdateView

from .permissions import AdminRequiredMixin, TenantRequiredMixin


class MasterListView(TenantRequiredMixin, ListView):
    template_name = "core/master_list.html"
    context_object_name = "records"
    search_fields = ()
    title = ""
    create_url = ""
    update_url = ""

    def get_queryset(self):
        queryset = super().get_queryset()
        search = self.request.GET.get("q", "").strip()
        if search:
            query = Q()
            for field in self.search_fields:
                query |= Q(**{f"{field}__icontains": search})
            queryset = queryset.filter(query)
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            title=self.title,
            create_url=self.create_url,
            update_url=self.update_url,
            search=self.request.GET.get("q", ""),
        )
        return context


class MasterCreateView(AdminRequiredMixin, TenantRequiredMixin, CreateView):
    template_name = "core/master_form.html"
    title = ""

    def form_valid(self, form):
        form.instance.tenant_id = self.request.user.tenant_id
        return super().form_valid(form)

    def get_context_data(self, **kwargs):
        return super().get_context_data(title=self.title, **kwargs)


class MasterUpdateView(AdminRequiredMixin, TenantRequiredMixin, UpdateView):
    template_name = "core/master_form.html"
    title = ""

    def get_context_data(self, **kwargs):
        return super().get_context_data(title=self.title, **kwargs)
