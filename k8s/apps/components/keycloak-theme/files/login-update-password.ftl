<#import "template.ftl" as layout>
<#-- 欄位錯誤各自畫在欄位下方（不再把第一個錯誤塞進頂端橫幅）；沒有欄位錯誤時才交給版型顯示 Keycloak 的 message。 -->
<@layout.registrationLayout displayMessage=!messagesPerField.existsError('password', 'password-new', 'password-confirm'); section>
    <#if section = "header">
        ${msg("updatePasswordTitle")}
    <#elseif section = "description">
        ${msg("updatePasswordSubtitle")}
    <#elseif section = "form">
        <form id="kc-passwd-update-form" action="${url.loginAction}" method="post">
            <input type="text" id="username" name="username" value="${username}" autocomplete="username" readonly="readonly" style="display:none;" />

            <#-- 密碼政策的錯誤有時以欄位錯誤、有時以整頁 message 回來：後者由版型畫在上方（id=chepb-message），欄位一樣要標記並連過去 -->
            <#assign messageIsError = message?has_content && message.type = 'error'>
            <@layout.passwordField id="password-new" name="password-new" label=msg("passwordNew") autocomplete="new-password" autofocus=true
                invalid=messageIsError describedby=messageIsError?then("chepb-message", "")
                error=messagesPerField.existsError('password-new', 'password')?then(messagesPerField.getFirstError('password-new', 'password'), "")/>
            <@layout.passwordField id="password-confirm" name="password-confirm" label=msg("passwordConfirm") autocomplete="new-password"
                match="password-new" mismatch=msg("notMatchPasswordMessage")
                error=messagesPerField.existsError('password-confirm')?then(messagesPerField.get('password-confirm'), "")/>

            <#-- 規則清單取自 realm 的密碼政策（passwordPolicies），數字與哪些規則存在都不寫死在文案裡：
                 先前清單是手寫的，en 寫 8 碼而 realm 是 12，同一頁依語系告訴使用者不同規則。 -->
            <#assign rules = []>
            <#if passwordPolicies??>
                <#if passwordPolicies.length??><#assign rules += [msg("pwReqLength", passwordPolicies.length)]></#if>
                <#if passwordPolicies.maxLength??><#assign rules += [msg("pwReqMaxLength", passwordPolicies.maxLength)]></#if>
                <#if passwordPolicies.lowerCase??><#assign rules += [msg("pwReqLower", passwordPolicies.lowerCase)]></#if>
                <#if passwordPolicies.upperCase??><#assign rules += [msg("pwReqUpper", passwordPolicies.upperCase)]></#if>
                <#if passwordPolicies.digits??><#assign rules += [msg("pwReqDigit", passwordPolicies.digits)]></#if>
                <#if passwordPolicies.specialChars??><#assign rules += [msg("pwReqSpecial", passwordPolicies.specialChars)]></#if>
                <#if passwordPolicies.notUsername!false><#assign rules += [msg("pwReqNotUsername")]></#if>
                <#if passwordPolicies.notEmail!false><#assign rules += [msg("pwReqNotEmail")]></#if>
                <#if passwordPolicies.passwordHistory??><#assign rules += [msg("pwReqHistory", passwordPolicies.passwordHistory)]></#if>
            </#if>
            <#if rules?has_content>
                <div class="chepb-info-card">
                    <@layout.icon name="info"/>
                    <div>
                        <strong>${msg("passwordRequirements")}</strong>
                        <ul>
                            <#list rules as rule><li>${rule}</li></#list>
                        </ul>
                    </div>
                </div>
            </#if>

            <div class="chepb-btn-group">
                <button type="submit" class="chepb-btn-primary">${msg("updatePasswordTitle")}</button>
                <#if isAppInitiatedAction?? && isAppInitiatedAction>
                    <button type="submit" name="cancel-aia" value="true" class="chepb-btn-secondary">${msg("doCancel")}</button>
                </#if>
            </div>
        </form>

        <@layout.restartLink/>
    </#if>
</@layout.registrationLayout>
