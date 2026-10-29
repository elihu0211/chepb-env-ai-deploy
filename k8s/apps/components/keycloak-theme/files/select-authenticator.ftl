<#import "template.ftl" as layout>
<#-- 資料來源是 auth.authenticationSelections（上游 26.x 的 AuthenticationContextBean），選項以 POST
     authenticationExecution 送出；先前用的 auth.authenticationSelectionList 在上游不存在，一走到這頁就是
     FreeMarker 錯誤。displayName／helpText 是 message key，要過 msg()。 -->
<@layout.registrationLayout displayMessage=false; section>
    <#if section = "header">
        ${msg("selectAuthenticatorTitle")}
    <#elseif section = "description">
        ${msg("selectAuthenticatorMsg")}
    <#elseif section = "form">
        <ul class="chepb-authenticator-list">
            <#list auth.authenticationSelections as selection>
                <li>
                    <form action="${url.loginAction}" method="post">
                        <input type="hidden" name="authenticationExecution" value="${selection.authExecId}">
                        <button type="submit" class="chepb-authenticator-item">
                            <span class="chepb-authenticator-text">
                                <span class="chepb-authenticator-name">${msg(selection.displayName)}</span>
                                <#if selection.helpText?has_content>
                                    <span class="chepb-authenticator-hint">${msg(selection.helpText)}</span>
                                </#if>
                            </span>
                            <@layout.icon name="chevron-right"/>
                        </button>
                    </form>
                </li>
            </#list>
        </ul>

        <@layout.restartLink/>
    </#if>
</@layout.registrationLayout>
