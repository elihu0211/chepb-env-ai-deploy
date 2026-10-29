<#import "template.ftl" as layout>
<#-- 標題與圖示依 message.type 決定（版型的橫幅也是），不是一律「操作成功」：先前連錯誤訊息也套綠色打勾的成功標題。
     Keycloak 有給 messageHeader（已本地化的專屬標題）就用它。 -->
<@layout.registrationLayout; section>
    <#if section = "header">
        <#if messageHeader??>
            ${kcSanitize(msg("${messageHeader}"))?no_esc}
        <#else>
            <#switch message.type>
                <#case "success">${msg("infoTitleSuccess")}<#break>
                <#case "warning">${msg("infoTitleWarning")}<#break>
                <#case "error">${msg("infoTitleError")}<#break>
                <#default>${msg("infoTitleInfo")}
            </#switch>
        </#if>
    <#elseif section = "form">
        <#if skipLink??>
        <#else>
            <#if actionUri?has_content>
                <a href="${actionUri}" class="chepb-btn-primary chepb-btn-link">${msg("proceedWithAction")}</a>
            <#elseif pageRedirectUri?has_content>
                <a href="${pageRedirectUri}" class="chepb-btn-primary chepb-btn-link">${msg("backToApp")}</a>
            <#elseif client?? && client.baseUrl?has_content>
                <a href="${client.baseUrl}" class="chepb-btn-primary chepb-btn-link">${msg("backToApp")}</a>
            <#else>
                <a href="${url.loginRestartFlowUrl}" class="chepb-btn-primary chepb-btn-link">${msg("backToLogin")}</a>
            </#if>
        </#if>
    </#if>
</@layout.registrationLayout>
