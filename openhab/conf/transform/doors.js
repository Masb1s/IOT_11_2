(function (input) {
    try {
        var d = JSON.parse(input);
        return d.doors_open ? "Відчинені" : "Зачинені";
    } catch (e) {
        return input;
    }
})(input)