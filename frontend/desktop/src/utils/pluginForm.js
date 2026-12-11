/**
 * 执行第三方插件下发的 renderform 表单代码。
 *
 * 插件表单是插件开发者提供的可执行代码，前端无法完全沙箱化；
 * 这里用 new Function 在全局作用域执行，避免像 eval 那样让插件代码读取
 * 调用方的闭包变量与 this，缩小被注入代码可触达的范围。
 * @param {String} code 插件表单代码
 */
export function executePluginForm (code) {
    if (typeof code !== 'string' || !code) {
        return
    }
    /* eslint-disable-next-line no-new-func */
    const runPluginForm = new Function(code)
    runPluginForm()
}

export default executePluginForm
