# kotlinx.serialization keeps generated serializers via @Serializable
-keepattributes *Annotation*, InnerClasses
-dontnote kotlinx.serialization.**
-keepclassmembers class ai.monid.freetools.** {
    *** Companion;
}
-keepclasseswithmembers class ai.monid.freetools.** {
    kotlinx.serialization.KSerializer serializer(...);
}
