package com.acme.alert

class SmsNotifier(private val formatter: Formatter) : Notifier {
    override fun notify(text: String) {
        println(formatter.short(text))
    }
}
