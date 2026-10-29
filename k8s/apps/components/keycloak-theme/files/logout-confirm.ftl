<#import "template.ftl" as layout>
<@layout.registrationLayout displayMessage=false; section>
    <#if section = "header">
        ${msg("logoutConfirmTitle")}
    <#elseif section = "description">
        ${msg("logoutConfirmHeader")}
    <#elseif section = "form">
        <form action="${url.logoutConfirmAction}" method="post">
            <input type="hidden" name="session_code" value="${logoutConfirm.code}">
            <div class="chepb-btn-group">
                <button type="submit" id="kc-logout" name="confirmLogout" value="true" class="chepb-btn-primary">${msg("doLogout")}</button>
                <#if !logoutConfirm.skipLink && logoutConfirm.cancelUrl?has_content>
                    <a href="${logoutConfirm.cancelUrl}" class="chepb-btn-secondary">${msg("doDecline")}</a>
                </#if>
            </div>
        </form>
    </#if>
</@layout.registrationLayout>
