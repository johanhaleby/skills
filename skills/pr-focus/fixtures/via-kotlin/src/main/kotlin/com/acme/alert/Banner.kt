package com.acme.alert

class Banner : Notifier {
    override fun notify(text: String) {
        if (text.isEmpty()) throw AlertFailedException("empty")
        println(Formatter().short(text))
    }
}
