<#import "template.ftl" as layout>
<@layout.registrationLayout; section>
    <#if section = "header">
        ${msg("verifyEmailTitle")}
    <#elseif section = "description">
        ${msg("verifyEmailMsg")}
    <#elseif section = "form">
        <div class="chepb-info-card">
            <@layout.icon name="mail"/>
            <span><#if user?? && user.email?has_content>${user.email}<#else>${msg("verifyEmailGeneric")}</#if></span>
        </div>

        <a href="${url.loginAction}" class="chepb-btn-secondary">${msg("verifyEmailResend")}</a>

        <@layout.restartLink/>
    </#if>
</@layout.registrationLayout>
