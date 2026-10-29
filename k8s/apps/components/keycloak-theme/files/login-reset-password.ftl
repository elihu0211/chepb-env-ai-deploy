<#import "template.ftl" as layout>
<@layout.registrationLayout displayMessage=false; section>
    <#if section = "header">
        ${msg("resetPasswordTitle")}
    <#elseif section = "form">
        <div class="chepb-info-card">
            <@layout.icon name="info"/>
            <span>${msg("resetPasswordAdminMsg")}</span>
        </div>

        <a href="${url.loginUrl}" class="chepb-btn-primary chepb-btn-link">${msg("backToLogin")}</a>
    </#if>
</@layout.registrationLayout>
