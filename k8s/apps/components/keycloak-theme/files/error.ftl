<#import "template.ftl" as layout>
<#-- 刻意不顯示 message.summary：Keycloak 的協定層錯誤會帶出「找不到客戶端」「參數無效：redirect_uri」
     這類設定細節，可被用來列舉 client 與測試 redirect_uri 白名單（115 年滲透測試初測「未關閉除錯以及
     錯誤訊息」）。細節不會遺失：Keycloak 對每次失敗都記一筆 LOGIN_ERROR 事件（含 error=client_not_found／
     invalid_redirect_uri 等），查 Loki 即可。所以這頁 displayMessage=false，自己畫通用訊息。 -->
<@layout.registrationLayout displayMessage=false; section>
    <#if section = "header">
        ${msg("errorTitle")}
    <#elseif section = "form">
        <@layout.banner type="error">${msg("errorRequestFailed")}</@layout.banner>

        <#if skipLink??>
        <#else>
            <#if client?? && client.baseUrl?has_content>
                <a href="${client.baseUrl}" class="chepb-btn-primary chepb-btn-link">${msg("backToApp")}</a>
            <#else>
                <a href="${url.loginRestartFlowUrl}" class="chepb-btn-primary chepb-btn-link">${msg("backToLogin")}</a>
            </#if>
        </#if>
    </#if>
</@layout.registrationLayout>
