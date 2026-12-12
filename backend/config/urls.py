"""
URL configuration for willchain_config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.conf import settings
from django.conf.urls.static import static
from django.urls import include, path

urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/v1/auth/', include('apps.accounts.urls')),
    path('api/v1/', include('apps.audit.urls')),
    path('api/v1/', include('apps.beneficiaries.urls')),
    path('api/v1/', include('apps.documents.urls')),
    path('api/v1/wills/', include('apps.wills.urls')),
    path('api/v1/verification/', include('apps.verification.urls')),
    path('api/v1/ai/', include('apps.ai_services.urls')),
    path('api/v1/', include('apps.integrity.urls')),
    path('api/v1/workflow/', include('apps.workflow.urls')),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
