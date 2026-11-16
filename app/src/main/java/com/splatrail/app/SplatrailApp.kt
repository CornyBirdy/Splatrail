package com.splatrail.app

import android.app.Application
import com.splatrail.app.data.AppDatabase
import com.splatrail.app.data.SessionRepository
import com.splatrail.app.data.SettingsStore

class SplatrailApp : Application() {
    val database by lazy { AppDatabase.create(this) }
    val repository by lazy { SessionRepository(this, database.sessionDao()) }
    val settings by lazy { SettingsStore(this) }
}
