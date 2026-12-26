// CSS Modules 在测试里返回类名本身，方便按类名断言。
module.exports = new Proxy(
    {},
    {
        get(_target, name) {
            return name === '__esModule' ? false : String(name);
        },
    },
);
